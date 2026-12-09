import asyncio

import pytest

# 注意：`ATRI.system.agent.*` 的导入需要 nonebot 已初始化（由 conftest 的 session fixture 完成），
# 收集阶段早于 fixture，因此所有相关导入都必须放在测试函数/夹具内部（与 test_agent_file.py 一致）。


def _parse_skill_text(text):
    from ATRI.system.agent.agent.skills.loader import parse_skill_text

    return parse_skill_text(text)


def _skill_manager_cls():
    from ATRI.system.agent.agent.skills.manage import SkillManager

    return SkillManager


def _model():
    from ATRI.system.agent.agent.skills import model

    return model


def _config():
    from ATRI.system.agent.config import config

    return config


@pytest.fixture(autouse=True)
def _empty_skill_switches():
    """本机可能把某个内置技能配成内嵌/停用，用例一律从两个开关都为空开始。"""
    config = _config()
    keys = ("skills_disable", "skills_embed")
    previous = {key: list(config.get(key) or []) for key in keys}
    for key in keys:
        config.set(key, [])
    yield
    for key, value in previous.items():
        config.set(key, value)


@pytest.fixture
def manager(tmp_path):
    """隔离的用户技能目录；开关状态仍在 AgentConfig 中，测试后清理。"""
    skill_manager = _skill_manager_cls()(user_dir=tmp_path / "skills")
    yield skill_manager


# ---- frontmatter 解析 ----


def test_parse_skill_text_with_frontmatter():
    meta, content = _parse_skill_text("---\ndescription: 说明\n---\n\n# 标题\n正文\n")
    assert meta == {"description": "说明"}
    assert content == "# 标题\n正文\n"


def test_parse_skill_text_without_frontmatter():
    text = "# 标题\n正文\n"
    meta, content = _parse_skill_text(text)
    assert meta == {}
    assert content == text


def test_parse_skill_text_unterminated_frontmatter():
    text = "---\ndescription: 说明\n\n# 标题\n"
    meta, content = _parse_skill_text(text)
    assert meta == {}
    assert content == text


def test_parse_skill_text_broken_yaml():
    text = "---\ndescription: [未闭合\n---\n正文\n"
    meta, content = _parse_skill_text(text)
    assert meta == {}
    assert content == text


def test_parse_skill_text_crlf():
    meta, content = _parse_skill_text("---\r\ndescription: 说明\r\n---\r\n正文\r\n")
    assert meta == {"description": "说明"}
    assert content == "正文\r\n"


# ---- 名称校验 ----


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".hidden",
        "a/b",
        "a\\b",
        "a:b",
        "a*b",
        "a?b",
        'a"b',
        "a<b",
        "a>b",
        "a|b",
        " x",
    ],
)
def test_invalid_skill_name(name):
    assert _model().validate_skill_name(name) is not None


def test_valid_skill_name():
    validate = _model().validate_skill_name
    assert validate("farm") is None
    assert validate("中文技能名") is None


# ---- 双目录合并 ----


def test_builtin_only(manager):
    source = _model().SkillSource
    skill = manager.get("farm")
    assert skill is not None
    assert skill.source is source.BUILTIN
    assert skill.source_label == "内置"
    assert skill.enabled is True
    assert skill.embedded is False


def test_builtin_skills_present(manager):
    """随包分发的内置技能都在。

    `file_ops` 不在此列：它的正文在插件自有目录（function_plugins/），
    由功能插件读进内存，不会被通用技能目录扫描到。
    """
    names = {s.name for s in manager.list_all()}
    assert {"checkin", "farm", "fishing", "chat_group", "home_life"} <= names
    assert "file_ops" not in names


def test_builtin_skills_carry_frontmatter(manager):
    """内置技能都补齐了索引需要的元数据（防止新增技能又回到无说明状态）。"""
    skills = {s.name: s for s in manager.list_all()}
    for name in ("checkin", "farm", "fishing", "chat_group", "home_life"):
        skill = skills[name]
        assert skill.description, f"{name} 缺少 description"
        assert skill.when_to_use, f"{name} 缺少 when_to_use"
        assert skill.priority > 0, f"{name} 应参与索引排序"
        assert skill.source_label == "内置"


def test_user_skill_and_directories(manager):
    source = _model().SkillSource
    skill = manager.save_user("my_skill", "我的技能", "正文内容")
    assert skill.source is source.USER
    assert skill.description == "我的技能"
    assert "正文内容" in skill.content
    assert (manager.user_dir / "my_skill.md").is_file()

    # 用户不能与用户同名：再保存即覆盖（编辑语义）
    manager.save_user("my_skill", "改过的说明", "新正文")
    skill = manager.get("my_skill")
    assert skill.description == "改过的说明"
    assert len([s for s in manager.list_all() if s.name == "my_skill"]) == 1


def test_user_overrides_builtin(manager):
    source = _model().SkillSource
    manager.save_user("farm", "覆盖说明", "覆盖正文")
    skill = manager.get("farm")
    assert skill.source is source.MODIFIED
    assert skill.source_label == "内置（已修改）"
    assert skill.description == "覆盖说明"


def test_delete_user_skill(manager):
    manager.save_user("temp_skill", "说明", "正文")
    assert manager.delete_user("temp_skill") is True
    assert manager.get("temp_skill") is None


def test_delete_builtin_refused(manager):
    source = _model().SkillSource
    with pytest.raises(ValueError):
        manager.delete_user("farm")
    # 内置文件必须仍然存在
    assert manager.get("farm").source is source.BUILTIN


def test_delete_override_restores_builtin(manager):
    source = _model().SkillSource
    manager.save_user("farm", "覆盖说明", "覆盖正文")
    assert manager.delete_user("farm") is True
    skill = manager.get("farm")
    assert skill.source is source.BUILTIN
    assert skill.description != "覆盖说明"


def test_invalid_name_rejected(manager):
    with pytest.raises(ValueError):
        manager.save_user("../evil", "说明", "正文")
    with pytest.raises(ValueError):
        manager.save_user("a/b", "说明", "正文")
    # 写路径只拼接用户目录，非法名不得落到内置目录
    assert not (manager.user_dir.parent / "evil.md").exists()


# ---- 两个开关 ----


def test_enable_and_embed_switches(manager):
    config = _config()
    manager.set_enabled("farm", False)
    assert manager.get("farm").enabled is False
    assert "farm" in config.get("skills_disable")
    assert "farm" not in {s.name for s in manager.list_queryable()}

    manager.set_enabled("farm", True)
    assert manager.get("farm").enabled is True
    assert "farm" not in config.get("skills_disable")

    manager.set_embedded("farm", True)
    assert manager.get("farm").embedded is True
    assert "farm" in config.get("skills_embed")
    # 内嵌技能不进可查询列表
    assert "farm" not in {s.name for s in manager.list_queryable()}
    assert manager.get_embedded_prompt() != ""

    manager.set_embedded("farm", False)
    assert manager.get_embedded_prompt() == ""


def test_embedded_requires_enabled(manager):
    manager.set_embedded("farm", True)
    manager.set_enabled("farm", False)
    # enabled=false 时两处都不出现
    assert manager.get_embedded_prompt() == ""
    assert "farm" not in {s.name for s in manager.list_queryable()}


def test_state_kept_after_override_deleted(manager):
    """状态按技能名记录：删除覆盖恢复内置时不清开关。"""
    source = _model().SkillSource
    manager.set_enabled("farm", False)
    manager.save_user("farm", "覆盖说明", "覆盖正文")
    assert manager.delete_user("farm") is True
    assert manager.get("farm").source is source.BUILTIN
    assert manager.get("farm").enabled is False


def test_pure_user_delete_clears_toggles(manager):
    config = _config()
    manager.save_user("temp_skill", "说明", "正文")
    manager.set_enabled("temp_skill", False)
    manager.set_embedded("temp_skill", True)
    assert manager.delete_user("temp_skill") is True
    assert "temp_skill" not in (config.get("skills_disable") or [])
    assert "temp_skill" not in (config.get("skills_embed") or [])


def test_toggle_unknown_skill(manager):
    with pytest.raises(ValueError):
        manager.set_enabled("__nope__", False)
    with pytest.raises(ValueError):
        manager.set_embedded("__nope__", True)


def test_description_fallback_to_body(manager):
    manager.user_dir.mkdir(parents=True, exist_ok=True)
    (manager.user_dir / "no_desc.md").write_text(
        "# 首行标题\n\n正文\n", encoding="utf-8"
    )
    manager.invalidate()
    assert manager.get("no_desc").description == "首行标题"


def test_declared_name_mismatch_ignored(manager):
    manager.user_dir.mkdir(parents=True, exist_ok=True)
    (manager.user_dir / "real_name.md").write_text(
        "---\nname: other_name\ndescription: 说明\n---\n正文\n", encoding="utf-8"
    )
    manager.invalidate()
    assert manager.get("other_name") is None
    assert manager.get("real_name") is not None


# ---- 两个新 FC ----


def _call(name, data=None):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    return asyncio.run(
        FunctionCallingManager.call(
            name,
            FunctionCallingData(sender_id="", chat_id="", sender=None, data=data or {}),
        )
    )


def test_skills_fc():
    result = _call("skills")
    assert "farm" in result
    assert "内置" in result


def test_skill_fc():
    result = _call("skill", {"name": "farm"})
    assert result.startswith("# farm")


def test_skill_fc_returns_override_then_restores():
    """§8-3：同名用户文件生效时 FC 返回用户版正文，删除后恢复内置版正文。"""
    from ATRI.system.agent.agent.skills import skill_manager

    skill_manager.invalidate()
    builtin_body = _call("skill", {"name": "farm"})
    try:
        skill_manager.save_user("farm", "覆盖说明", "覆盖正文")
        assert "覆盖正文" in _call("skill", {"name": "farm"})
        assert "内置（已修改）" in _call("skills")
    finally:
        skill_manager.delete_user("farm")
        skill_manager.invalidate()
    assert _call("skill", {"name": "farm"}) == builtin_body


def test_skill_fc_unknown_and_disabled():
    from ATRI.system.agent.agent.skills import skill_manager

    config = _config()
    assert "不存在" in _call("skill", {"name": "__nope__"})
    assert "请提供技能名" in _call("skill", {"name": "  "})

    previous = list(config.get("skills_disable") or [])
    try:
        skill_manager.set_enabled("farm", False)
        assert "已被停用" in _call("skill", {"name": "farm"})
        assert "farm" not in _call("skills")
    finally:
        config.set("skills_disable", previous)


def test_embedded_skill_not_queryable():
    from ATRI.system.agent.agent.skills import skill_manager

    config = _config()
    previous = list(config.get("skills_embed") or [])
    try:
        skill_manager.set_embedded("farm", True)
        assert "farm" not in _call("skills")
        assert "已直接写入你的提示词" in _call("skill", {"name": "farm"})
    finally:
        config.set("skills_embed", previous)


@pytest.mark.asyncio
async def test_embedded_skill_lands_in_thinking_prompt(monkeypatch):
    """§8-3：内嵌正文真的出现在思考提示词的 `#你的技能` 小节，且停用后消失。"""
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.agent.user import User
    from ATRI.system.agent.brain.thinking import ThinkingModel

    class _FakeMessage:
        async def get_message(self, bot):
            return "你好"

    class _FakeHistory:
        sender = "10000"
        time = "2026年01月01日周四-10时00分"
        message = _FakeMessage()

    async def build_prompt():
        return await ThinkingModel.get_prompt(
            "10000", "10000", User(), None, _FakeHistory(), None
        )

    config = _config()
    previous_embed = list(config.get("skills_embed") or [])
    previous_disable = list(config.get("skills_disable") or [])
    try:
        skill_manager.invalidate()
        skill_manager.set_embedded("farm", True)
        prompt = await build_prompt()
        assert "#你的技能" in prompt
        section = prompt.split("#你的技能", 1)[1]
        assert "田地与位置" in section, "内嵌技能的正文应进入提示词"

        # 停用后即便内嵌开关仍在，正文也不出现，索引里也没有它
        skill_manager.set_enabled("farm", False)
        prompt = await build_prompt()
        assert "田地与位置" not in prompt
        assert "- farm [" not in prompt
        skill_manager.set_enabled("farm", True)

        # 取消内嵌后正文消失，但技能目录里仍有它
        skill_manager.set_embedded("farm", False)
        prompt = await build_prompt()
        assert "田地与位置" not in prompt
        assert "- farm [" in prompt
    finally:
        config.set("skills_embed", previous_embed)
        config.set("skills_disable", previous_disable)
        skill_manager.invalidate()
