"""家的修改交给家模型：她只给意图，格式与上限由程序把关。"""

import asyncio

from ATRI.system.agent.agent.life.home import (
    MAX_HOME_ATTEMPTS,
    MAX_SECTION_CHARS,
    HomeStore,
)


class _FakeResponse:
    def __init__(self, content: str):
        self.content = content


def _store(tmp_path) -> HomeStore:
    store = HomeStore(tmp_path / "life")
    store.ensure()
    return store


def _patch_llm(monkeypatch, *, has_slot: bool = True, reply: str = ""):
    from ATRI.system.agent import llm as llm_pkg

    monkeypatch.setattr(llm_pkg.llm_manager, "has_slot", lambda slot: has_slot)

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        return _FakeResponse(reply)

    monkeypatch.setattr(llm_pkg.llm_manager, "call_agent", fake_call)


def test_rewrite_needs_model(tmp_path, monkeypatch):
    _patch_llm(monkeypatch, has_slot=False)
    store = _store(tmp_path)
    before = store.read()

    result = asyncio.run(store.rewrite("客厅", "想加一台唱机"))

    assert "家模型" in result
    assert store.read() == before


def test_rewrite_applies_model_body(tmp_path, monkeypatch):
    _patch_llm(monkeypatch, reply='{"body": "旧沙发、木茶几。"}')
    store = _store(tmp_path)

    result = asyncio.run(store.rewrite("客厅", "去掉唱机"))

    assert "已更新" in result
    assert "旧沙发" in store.read()
    assert "一台唱机，墙边立着一排旧唱片" not in store.read()
    assert "铺着米色被单的床" in store.read(), "只改那一节，其它房间不动"


def test_rewrite_rejects_empty_body(tmp_path, monkeypatch):
    _patch_llm(monkeypatch, reply="{}")
    store = _store(tmp_path)
    before = store.read()

    result = asyncio.run(store.rewrite("客厅", "随便"))

    assert "body 为空" in result
    assert store.read() == before


def test_rewrite_rejects_bad_json(tmp_path, monkeypatch):
    _patch_llm(monkeypatch, reply="我觉得可以加个唱机")
    store = _store(tmp_path)
    before = store.read()

    result = asyncio.run(store.rewrite("客厅", "加唱机"))

    assert "JSON" in result
    assert store.read() == before


def test_rewrite_rejects_overlong_body(tmp_path, monkeypatch):
    long_body = "唱机。" * (MAX_SECTION_CHARS // 3 + 10)
    _patch_llm(monkeypatch, reply='{"body": "' + long_body + '"}')
    store = _store(tmp_path)
    before = store.read()

    result = asyncio.run(store.rewrite("客厅", "加很多"))

    assert "超过" in result
    assert store.read() == before


def test_rewrite_allows_many_items(tmp_path, monkeypatch):
    """容器里的物品数量不设上限。"""
    items = "\\n".join(f"- 东西{i}" for i in range(40))
    _patch_llm(monkeypatch, reply='{"body": "### 冰箱\\n' + items + '\\n"}')
    store = _store(tmp_path)

    result = asyncio.run(store.rewrite("容器", "冰箱塞满"))

    assert "已更新" in result
    assert len(store.containers()["冰箱"]) == 40


def test_rewrite_unknown_section(tmp_path, monkeypatch):
    _patch_llm(monkeypatch, reply='{"body": "x"}')
    store = _store(tmp_path)

    result = asyncio.run(store.rewrite("车库", "放辆车"))

    assert "家里没有" in result


def test_rewrite_runs_section_validation(tmp_path, monkeypatch):
    """模型写出重名容器时，写入校验仍然拦住。"""
    _patch_llm(
        monkeypatch, reply='{"body": "### 衣柜\\n- 白裙\\n### 衣柜\\n- 帽子\\n"}'
    )
    store = _store(tmp_path)
    before = store.read()

    result = asyncio.run(store.rewrite("容器", "加帽子"))

    assert "重名" in result
    assert store.read() == before


def test_rewrite_retries_with_feedback(tmp_path, monkeypatch):
    """第一次给出坏 JSON，回传问题后第二次成功。"""
    from ATRI.system.agent import llm as llm_pkg

    calls: list[str] = []
    replies = ["我觉得可以加个唱机", '{"body": "旧沙发、木茶几。"}']

    monkeypatch.setattr(llm_pkg.llm_manager, "has_slot", lambda slot: True)

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        calls.append(prompt)
        return _FakeResponse(replies[min(len(calls) - 1, len(replies) - 1)])

    monkeypatch.setattr(llm_pkg.llm_manager, "call_agent", fake_call)
    store = _store(tmp_path)

    result = asyncio.run(store.rewrite("客厅", "去掉唱机"))

    assert len(calls) == 2
    assert "上一次的输出有问题" in calls[1], "第二次要把问题带上"
    assert "已更新" in result


def test_rewrite_gives_up_after_max_attempts(tmp_path, monkeypatch):
    """一直不合格时，试满次数后放弃并说明原因。"""
    from ATRI.system.agent import llm as llm_pkg

    calls = []
    monkeypatch.setattr(llm_pkg.llm_manager, "has_slot", lambda slot: True)

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        calls.append(prompt)
        return _FakeResponse("{}")

    monkeypatch.setattr(llm_pkg.llm_manager, "call_agent", fake_call)
    store = _store(tmp_path)
    before = store.read()

    result = asyncio.run(store.rewrite("客厅", "改一下"))

    assert len(calls) == MAX_HOME_ATTEMPTS
    assert "已尝试" in result and "空" in result
    assert store.read() == before


def test_rewrite_reports_section_rule(tmp_path, monkeypatch):
    """章节规则不通过时把规则原文回传，而不是笼统报错。"""
    from ATRI.system.agent import llm as llm_pkg

    calls = []
    replies = [
        '{"body": "### 衣柜\\n- 白裙\\n### 衣柜\\n- 帽子\\n"}',
        '{"body": "### 衣柜\\n- 白裙\\n- 帽子\\n"}',
    ]

    monkeypatch.setattr(llm_pkg.llm_manager, "has_slot", lambda slot: True)

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        calls.append(prompt)
        return _FakeResponse(replies[min(len(calls) - 1, len(replies) - 1)])

    monkeypatch.setattr(llm_pkg.llm_manager, "call_agent", fake_call)
    store = _store(tmp_path)

    result = asyncio.run(store.rewrite("容器", "加帽子"))

    assert len(calls) == 2
    assert "重名" in calls[1]
    assert "已更新" in result
