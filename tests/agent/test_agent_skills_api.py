import pytest


def _endpoint(path: str):
    from ATRI.system.webapi.api.tabs.agent import router

    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", None) == path
    )


def _paths() -> set[str]:
    from ATRI.system.webapi.api.tabs.agent import router

    return {getattr(route, "path", "") for route in router.routes}


@pytest.fixture
def clean_state():
    from ATRI.system.agent.config import config

    keys = (
        "function_calling_disable",
        "function_plugin_disable",
        "skills_disable",
        "skills_embed",
    )
    previous = {key: list(config.get(key) or []) for key in keys}
    yield
    for key, value in previous.items():
        config.set(key, value)


def _free_skill_name() -> str:
    """造一个不属于任何功能插件的临时技能（技能 CRUD 用例只操作它）。

    内置技能现在全部归入功能插件，list_standalone() 可能为空，
    因此这里临时写一个用户技能，用完由调用方删除。
    """
    from contextlib import suppress

    from ATRI.system.agent.agent.skills import skill_manager

    name = "__api_free_skill__"
    # 上一条用例异常退出可能留下同名文件，先清掉再建，保证从干净状态开始
    with suppress(ValueError):
        skill_manager.delete_user(name)
    skill_manager.save_user(name, "用例技能", "# 用例正文")
    return name


def test_routes_registered_without_doubled_prefix():
    paths = _paths()
    # 子模块不带 prefix，前缀由 agent 包级 router 提供
    for path in (
        "/agent/get_function_callings",
        "/agent/set_function_calling",
        "/agent/get_function_plugins",
        "/agent/set_function_plugin",
        "/agent/set_plugin_skill_state",
        "/agent/get_skills",
        "/agent/get_skill",
        "/agent/get_skill_read",
        "/agent/save_skill",
        "/agent/delete_skill",
        "/agent/set_skill_state",
    ):
        assert path in paths, path
    assert not any(p.startswith("/agent/agent") for p in paths)


@pytest.mark.asyncio
async def test_get_and_set_function_calling(clean_state):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config
    from ATRI.system.webapi.api.tabs.agent.function_calling import (
        SetFunctionCallingModel,
    )

    register_function_calling()

    result = await _endpoint("/agent/get_function_callings")()
    assert result.suc is True
    by_name = {item.name: item for item in result.data}
    # tree 现在是 file_ops 插件成员，接口会带上 plugin 供前端过滤
    assert "tree" in by_name
    assert by_name["tree"].manually_enabled is True
    assert by_name["tree"].can_enable is True
    assert by_name["tree"].args[0].name == "dir"
    assert by_name["tree"].plugin == "file_ops"
    # 独立功能没有 plugin 归属
    assert by_name["search"].plugin is None
    # 副作用调用与旧名对前端可见（改版/配置迁移要用）
    assert by_name["say"].returns_data is False
    assert by_name["say"].aliases == ["send_message"]
    assert by_name["search"].returns_data is True

    # 独立功能可以在本页开关
    ok = await _endpoint("/agent/set_function_calling")(
        SetFunctionCallingModel(name="search", enabled=False)
    )
    assert ok.suc is True
    assert ok.data.manually_enabled is False
    assert config.get("function_calling_disable") == ["search"]
    await _endpoint("/agent/set_function_calling")(
        SetFunctionCallingModel(name="search", enabled=True)
    )

    # 插件成员不走本页，被明确拒绝并指向插件页
    owned = await _endpoint("/agent/set_function_calling")(
        SetFunctionCallingModel(name="tree", enabled=False)
    )
    assert owned.suc is False
    assert owned.code == 400
    assert "功能插件" in owned.info

    missing = await _endpoint("/agent/set_function_calling")(
        SetFunctionCallingModel(name="__nope__", enabled=False)
    )
    assert missing.suc is False
    assert missing.code == 404

    # 接口只读注册表，不得触发 clear_all
    assert "tree" in FunctionCallingManager.function_calling


@pytest.mark.asyncio
async def test_get_function_callings_reports_can_enable_reason(clean_state):
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()
    result = await _endpoint("/agent/get_function_callings")()
    by_name = {item.name: item for item in result.data}
    item = by_name["profile"]
    assert item.can_enable is (item.can_enable_reason == "")
    if not item.can_enable:
        assert item.can_enable_reason == "未配置画像模型"


@pytest.mark.asyncio
async def test_set_function_calling_refuses_essential(clean_state):
    """核心功能（say）不能被关闭：接口拒绝且不落盘。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config
    from ATRI.system.webapi.api.tabs.agent.function_calling import (
        SetFunctionCallingModel,
    )

    register_function_calling()
    config.set("function_calling_disable", [])

    listed = await _endpoint("/agent/get_function_callings")()
    by_name = {item.name: item for item in listed.data}
    assert by_name["say"].always_enabled is True
    assert by_name["say"].manually_enabled is True
    assert by_name["tree"].always_enabled is False

    for name in ("say",):
        refused = await _endpoint("/agent/set_function_calling")(
            SetFunctionCallingModel(name=name, enabled=False)
        )
        assert refused.suc is False
        assert refused.code == 400
        assert "核心功能" in refused.info
        assert FunctionCallingManager.is_manually_enabled(name) is True

    assert config.get("function_calling_disable") == []

    # 重新打开是幂等的，不算错误
    reopened = await _endpoint("/agent/set_function_calling")(
        SetFunctionCallingModel(name="say", enabled=True)
    )
    assert reopened.suc is True
    assert reopened.data.manually_enabled is True


@pytest.mark.asyncio
async def test_set_settings_drops_essential_from_disable_list(clean_state):
    """设置页直接提交禁用列表时，核心功能会被剔除并给出 warning。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config

    register_function_calling()
    config.set("function_calling_disable", [])

    resp = await _endpoint("/agent/set_settings")(
        {"function_calling_disable": ["say", "tree"]}
    )
    assert resp.suc is True
    assert resp.warning is not None
    assert "say" in resp.warning
    # 核心功能被剔除，普通功能的开关照旧生效
    assert config.get("function_calling_disable") == ["tree"]
    assert FunctionCallingManager.is_manually_enabled("say") is True
    assert FunctionCallingManager.is_manually_enabled("tree") is False

    # 只提交合法名字时不产生 warning
    normal = await _endpoint("/agent/set_settings")(
        {"function_calling_disable": ["search"]}
    )
    assert normal.suc is True
    assert normal.warning is None
    assert config.get("function_calling_disable") == ["search"]


@pytest.mark.asyncio
async def test_set_plugin_function_state(clean_state):
    """插件页可以单独开关成员功能；不接受非插件成员；核心功能拒绝关闭。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.config import config
    from ATRI.system.webapi.api.tabs.agent.function_plugin import (
        SetFunctionPluginModel,
    )

    register_function_calling()
    config.set("function_calling_disable", [])
    config.set("function_plugin_disable", [])

    # get_function_plugins 带上成员的 enabled / always_enabled
    listed = await _endpoint("/agent/get_function_plugins")()
    by_name = {item.name: item for item in listed.data}
    file_ops = by_name["file_ops"]
    assert file_ops.enabled is True
    assert file_ops.functions == []
    rare_by_name = {item.name: item for item in file_ops.rare_functions}
    assert rare_by_name["tree"].enabled is True
    assert rare_by_name["tree"].rare is True
    assert rare_by_name["tree"].always_enabled is False

    # 关掉其中一个成员
    off = await _endpoint("/agent/set_plugin_function_state")(
        SetFunctionPluginModel(name="tree", enabled=False)
    )
    assert off.suc is True
    assert off.data.name == "file_ops"
    rare_after = {item.name: item for item in off.data.rare_functions}
    assert rare_after["tree"].enabled is False
    assert rare_after["read"].enabled is True
    assert config.get("function_calling_disable") == ["tree"]

    # 关插件本身不影响另一个成员的可开状态
    assert FunctionCallingManager.is_available("read") is True

    # 复位
    on = await _endpoint("/agent/set_plugin_function_state")(
        SetFunctionPluginModel(name="tree", enabled=True)
    )
    assert on.suc is True
    assert config.get("function_calling_disable") == []

    # 非插件成员 → 404
    outsider = await _endpoint("/agent/set_plugin_function_state")(
        SetFunctionPluginModel(name="search", enabled=False)
    )
    assert outsider.suc is False
    assert outsider.code == 404

    # 核心功能即便被插件声明也不允许关闭
    from ATRI.system.agent.agent.function_plugin.model import FunctionPlugin

    function_plugin_manager.register(
        FunctionPlugin(name="__core_probe__", functions=["say"])
    )
    try:
        refused = await _endpoint("/agent/set_plugin_function_state")(
            SetFunctionPluginModel(name="say", enabled=False)
        )
        assert refused.suc is False
        assert refused.code == 400
        assert "核心功能" in refused.info
        assert FunctionCallingManager.is_manually_enabled("say") is True
    finally:
        function_plugin_manager.unregister("__core_probe__")


@pytest.mark.asyncio
async def test_skills_crud_flow(clean_state):
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.webapi.api.tabs.agent.skills import (
        SaveSkillModel,
    )

    skill_manager.invalidate()
    name = _free_skill_name()
    try:
        listed = await _endpoint("/agent/get_skills")()
        assert listed.suc is True
        by_name = {item.name: item for item in listed.data}
        # 插件内技能不在技能页出现
        assert "file_ops" not in by_name
        # 普通内置技能出现在技能页
        for builtin in ("farm", "fishing", "checkin", "chat_group"):
            assert builtin in by_name
        assert name in by_name
        assert by_name[name].source == "user"
        assert by_name[name].deletable is True
        assert "content" not in listed.data[0].model_dump()

        detail = await _endpoint("/agent/get_skill")(name=name)
        assert detail.suc is True
        assert detail.data.content.startswith("#")

        missing = await _endpoint("/agent/get_skill")(name="__nope__")
        assert missing.suc is False
        assert missing.code == 404

        # 编辑用户技能
        saved = await _endpoint("/agent/save_skill")(
            SaveSkillModel(name=name, description="改后说明", content="# 改后正文")
        )
        assert saved.suc is True
        assert saved.data.source == "user"
        assert (
            "改后正文" in (await _endpoint("/agent/get_skill")(name=name)).data.content
        )

        # 不存在的技能 → 404
        absent = await _endpoint("/agent/delete_skill")(name="__nope__")
        assert absent.suc is False
        assert absent.code == 404

        # 删除用户技能
        removed = await _endpoint("/agent/delete_skill")(name=name)
        assert removed.suc is True
        assert (await _endpoint("/agent/get_skill")(name=name)).suc is False

        # 非法名 → 400（不会写入磁盘）
        illegal = await _endpoint("/agent/save_skill")(
            SaveSkillModel(name="../evil", description="", content="x")
        )
        assert illegal.suc is False
        assert illegal.code == 400
    finally:
        from contextlib import suppress

        with suppress(ValueError):
            skill_manager.delete_user(name)


@pytest.mark.asyncio
async def test_override_builtin_requires_standalone_skill(clean_state):
    """覆盖内置技能的前提：该技能不归任何功能插件。

    `farm` 是普通内置技能（不属于任何插件），因此可以正常覆盖；
    插件自带的 `file_ops` 则不能覆盖 —— 见 test_plugin_owned_skill_is_read_only。
    """
    from contextlib import suppress

    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.webapi.api.tabs.agent.skills import SaveSkillModel

    try:
        saved = await _endpoint("/agent/save_skill")(
            SaveSkillModel(name="farm", description="覆盖说明", content="# 覆盖正文")
        )
        assert saved.suc is True
        assert saved.data.source == "modified"
        assert saved.data.deletable is True
    finally:
        with suppress(ValueError):
            skill_manager.delete_user("farm")


@pytest.mark.asyncio
async def test_plugin_owned_skill_is_read_only(clean_state):
    """插件内技能：技能页的增删改一律拒绝，只留插件页的启用开关。"""
    from ATRI.system.webapi.api.tabs.agent.skills import (
        SaveSkillModel,
        SetSkillStateModel,
    )

    saved = await _endpoint("/agent/save_skill")(
        SaveSkillModel(name="file_ops", description="覆盖", content="# 覆盖正文")
    )
    assert saved.suc is False
    assert saved.code == 400
    assert "功能插件" in saved.info

    removed = await _endpoint("/agent/delete_skill")(name="file_ops")
    assert removed.suc is False
    assert removed.code == 400

    embedded = await _endpoint("/agent/set_skill_state")(
        SetSkillStateModel(name="file_ops", embedded=True)
    )
    assert embedded.suc is False
    assert embedded.code == 400

    # 启用开关在插件页操作（技能页不拦，但这不是 UI 路径）
    off = await _endpoint("/agent/set_skill_state")(
        SetSkillStateModel(name="file_ops", enabled=False)
    )
    assert off.suc is True
    assert off.data.enabled is False


@pytest.mark.asyncio
async def test_set_skill_state_endpoint(clean_state):
    from contextlib import suppress

    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config
    from ATRI.system.webapi.api.tabs.agent.skills import SetSkillStateModel

    skill_manager.invalidate()
    name = _free_skill_name()
    try:
        off = await _endpoint("/agent/set_skill_state")(
            SetSkillStateModel(name=name, enabled=False)
        )
        assert off.suc is True
        assert off.data.enabled is False
        assert name in config.get("skills_disable")

        embed = await _endpoint("/agent/set_skill_state")(
            SetSkillStateModel(name=name, embedded=True)
        )
        assert embed.suc is True
        assert embed.data.embedded is True
        assert name in config.get("skills_embed")

        on = await _endpoint("/agent/set_skill_state")(
            SetSkillStateModel(name=name, enabled=True, embedded=False)
        )
        assert on.suc is True
        assert on.data.enabled is True
        assert on.data.embedded is False
        assert name not in (config.get("skills_disable") or [])
        assert name not in (config.get("skills_embed") or [])

        empty = await _endpoint("/agent/set_skill_state")(SetSkillStateModel(name=name))
        assert empty.suc is False
        assert empty.code == 400

        unknown = await _endpoint("/agent/set_skill_state")(
            SetSkillStateModel(name="__nope__", enabled=False)
        )
        assert unknown.suc is False
        assert unknown.code == 404
    finally:
        with suppress(ValueError):
            skill_manager.delete_user(name)


def test_builtin_skill_files_are_read_only():
    """`res/data/agent/skills/` 下文件在任何接口路径下内容与 mtime 均不变。"""
    import os

    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.agent.skills.loader import BUILTIN_SKILLS_DIR

    before = {
        path.name: (path.read_text(encoding="utf-8"), os.stat(path).st_mtime_ns)
        for path in BUILTIN_SKILLS_DIR.glob("*.md")
    }
    assert before, "内置技能目录不应为空"

    skill_manager.save_user("farm", "覆盖说明", "覆盖正文")
    skill_manager.delete_user("farm")
    skill_manager.save_user("__readonly_probe__", "说明", "正文")
    skill_manager.delete_user("__readonly_probe__")

    after = {
        path.name: (path.read_text(encoding="utf-8"), os.stat(path).st_mtime_ns)
        for path in BUILTIN_SKILLS_DIR.glob("*.md")
    }
    assert after == before


@pytest.mark.asyncio
async def test_skill_read_preview_endpoint():
    """预览接口与 agent 的 skill() 用同一套章节/偏移协议。"""
    preview = await _endpoint("/agent/get_skill_read")(
        name="fishing", section="指令列表"
    )
    assert preview.suc is True
    assert "指令列表" in preview.data.text
    assert "核心流程" not in preview.data.text
    assert preview.data.chars == len(preview.data.text)
    assert preview.data.total >= preview.data.chars
    assert "核心流程" in preview.data.sections

    missing = await _endpoint("/agent/get_skill_read")(name="__nope__")
    assert missing.suc is False
    assert missing.code == 404
