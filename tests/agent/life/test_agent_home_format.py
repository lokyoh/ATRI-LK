"""家的 md 格式：固定章节、容器与摘要的边界行为。"""

from ATRI.system.agent.agent.life.home import (
    FIXED_SECTIONS,
    HOME_SUMMARY_BUDGET,
    MAX_HABITS_IN_SUMMARY,
    HomeStore,
    _split_sections,
)


def _store(tmp_path) -> HomeStore:
    store = HomeStore(tmp_path / "life")
    store.ensure()
    return store


def _drop_section(text: str, name: str) -> str:
    span = next(s for s in _split_sections(text) if s[1] == name)
    return (text[: span[2]] + text[span[3] :]).rstrip() + "\n"


def test_missing_section_does_not_wipe_home(tmp_path):
    """缺一节仍可写入，且下次 ensure 不会把整个家换成模板。"""
    store = _store(tmp_path)
    store.write(_drop_section(store.read(), "周边"))
    edited = store.read()
    store.ensure()
    assert store.read() == edited
    assert "客厅" in store.read()


def test_required_sections_still_rejected(tmp_path):
    store = _store(tmp_path)
    assert store.write(_drop_section(store.read(), "位置")) is False
    assert store.write(_drop_section(store.read(), "房间")) is False


def test_legacy_layout_is_rebuilt(tmp_path):
    (tmp_path / "life").mkdir(parents=True)
    (tmp_path / "life" / "home.md").write_text(
        "# 亚托莉的家\n\n## 位置\nx\n\n## 房间\n### 客厅\ny\n\n## 物品\n- z\n",
        encoding="utf-8",
    )

    store = _store(tmp_path)
    assert "## 物品" not in store.read()
    assert "## 容器" in store.read()
    assert list((tmp_path / "life" / "home_history").glob("*.md"))


def test_duplicate_container_rejected(tmp_path):
    store = _store(tmp_path)
    result = store.replace("容器", "### 衣柜\n- 白裙\n\n### 衣柜\n- 帽子\n")

    assert result.startswith("写入失败")
    assert "重名" in result
    assert store.containers()["衣柜"][0].startswith("白色连衣裙")


def test_container_nested_heading_rejected(tmp_path):
    store = _store(tmp_path)
    result = store.replace("容器", "### 衣柜\n- 白裙\n#### 上层\n- 帽子\n")

    assert result.startswith("写入失败")
    assert "不要再分" in result


def test_empty_containers_warns(tmp_path):
    store = _store(tmp_path)

    assert "没有衣物" in store.replace("容器", "")
    assert store.wardrobe() == ""


def test_summary_truncates_on_item_boundary(tmp_path):
    """超预算时按条目边界断，不留半句话。"""
    store = _store(tmp_path)
    habits = "\n".join(
        f"- 规矩{i}：这条规矩的说明写得比较长用来占位置" for i in range(20)
    )
    store.replace("习惯", habits)
    summary = store.summary()

    assert len(summary) <= HOME_SUMMARY_BUDGET
    assert not any(line.endswith("、") for line in summary.splitlines())
    habit_line = next(line for line in summary.splitlines() if line.startswith("习惯"))
    assert len(habit_line.split("、")) <= MAX_HABITS_IN_SUMMARY


def test_summary_keeps_every_fixed_section(tmp_path):
    store = _store(tmp_path)
    summary = store.summary()

    for name in ("位置", "房间", "周边", "习惯"):
        assert name in summary
    assert "容器" not in summary
    assert "衣柜" not in summary


def test_containers_roundtrip(tmp_path):
    store = _store(tmp_path)
    store.replace("容器", "### 衣柜\n- 白裙\n\n### 冰箱\n- 牛奶\n")

    assert store.containers() == {"衣柜": ["白裙"], "冰箱": ["牛奶"]}
    assert store.wardrobe() == "白裙"


def test_strip_heading_keeps_child_heading_without_blank_line(tmp_path):
    """`## 容器` 与 `### 衣柜` 之间没有空行时，也不能把衣柜标题吃掉。

    旧版 `_strip_heading` 用 while 连删多行，模板与手写文件常把父标题与
    第一个子标题贴在一起，于是「现有内容」里只剩衣柜条目、没有 `### 衣柜`。
    家模型照这份正文追加，写回后条目挂到 `## 容器` 底下，衣柜整段消失。
    """
    from ATRI.system.agent.agent.life.home import _strip_heading

    block = (
        "## 容器\n### 衣柜\n- 白色连衣裙：白天外出\n\n### 冰箱\n- 鸡蛋：三天前买的\n"
    )

    body = _strip_heading(block)
    assert body.startswith("### 衣柜")
    assert "### 冰箱" in body


def test_container_items_without_owner_rejected(tmp_path):
    """直接挂在 `## 容器` 下的条目读取时拿不到，写入必须拦住。"""
    store = _store(tmp_path)
    before = store.read()

    result = store.replace("容器", "- 白色连衣裙：白天外出\n\n### 冰箱\n- 鸡蛋\n")

    assert result.startswith("写入失败")
    assert "不属于任何容器" in result
    assert store.read() == before


def test_rooms_roundtrip(tmp_path):
    store = _store(tmp_path)
    store.replace("房间", "### 客厅\n新沙发。\n\n### 书房\n一张桌子。\n")

    assert store.rooms() == [("客厅", "新沙发。"), ("书房", "一张桌子。")]
    assert "书房" in store.summary()


def test_fixed_sections_exported(tmp_path):
    assert FIXED_SECTIONS == ("位置", "房间", "周边", "容器", "习惯")
    assert set(_store(tmp_path).section_bodies()) == set(FIXED_SECTIONS)
