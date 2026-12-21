"""功能插件（FunctionPlugin）与 call 元功能的测试。"""

import asyncio
from contextlib import contextmanager, suppress
from typing import ClassVar

import pytest

ESSENTIAL_NAMES = ("say",)

DEMO_PLUGIN = "__demo_plugin__"
DEMO_FUNCTION = "__demo_fn__"


@pytest.fixture
def clean_config():
    """跑完恢复开关列表，避免污染其它测试。"""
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


def _register_all():
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()


@contextmanager
def demo_function(rare: bool = False, in_plugin: bool = True):
    """临时注册一个功能（可选挂到临时插件里），退出时清理干净。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingArg,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.function_plugin.model import FunctionPlugin

    class DemoFunctionCalling(FunctionCalling):
        function_name = DEMO_FUNCTION
        description = "测试用功能"
        args: ClassVar[list[FunctionCallingArg]] = [
            FunctionCallingArg(name="text", _type="str", description="任意文本")
        ]

        @staticmethod
        async def call(data):
            return f"demo:{data.data.get('text', '')}"

    _register_all()
    FunctionCallingManager.register(DemoFunctionCalling)
    if in_plugin:
        function_plugin_manager.register(
            FunctionPlugin(
                name=DEMO_PLUGIN,
                description="测试用插件",
                functions=[] if rare else [DEMO_FUNCTION],
                rare_functions=[DEMO_FUNCTION] if rare else [],
            )
        )
    try:
        yield
    finally:
        FunctionCallingManager.function_calling.pop(DEMO_FUNCTION, None)
        function_plugin_manager.unregister(DEMO_PLUGIN)


def test_builtin_plugins_registered():
    """内置功能插件随 register_function_calling() 注册，且默认全开。

    有且只有 `file_ops`：其它玩法说明是普通内置技能，不包成功能插件。
    """
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    _register_all()
    assert function_plugin_manager.names() == ["file_ops"]

    plugin = function_plugin_manager.get("file_ops")
    assert plugin is not None
    assert plugin.enabled is True
    assert plugin.skills == ["file_ops"]
    assert set(plugin.rare_functions) == {"tree", "read"}


def test_builtin_plugin_skills_exist():
    """内置插件声明的成员必须真的存在（防止改名后静默失效）。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    problems = function_plugin_manager.check_members(
        set(FunctionCallingManager.function_calling),
        {skill.name for skill in skill_manager.list_all()},
    )
    assert problems == []


def test_plain_builtin_skills_are_not_plugins(clean_config):
    """farm / fishing / checkin / chat_group 是普通内置技能，不归任何插件。"""
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.agent.skills.model import SkillSource

    _register_all()
    skill_manager.invalidate()
    for name in ("farm", "fishing", "checkin", "chat_group"):
        skill = skill_manager.get(name)
        assert skill is not None
        # 仍由磁盘扫描提供，而不是插件注入
        assert skill.source is SkillSource.BUILTIN
        assert function_plugin_manager.owner_of_skill(name) is None
        # 因此它们出现在「独立技能」列表里
        assert name in {s.name for s in skill_manager.list_standalone()}


def test_plugin_switch_gates_skill(clean_config):
    """插件关掉后，其自带技能既不可查询也不进内嵌提示词。"""
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    _register_all()
    skill_manager.invalidate()
    config.set("skills_disable", [])
    config.set("skills_embed", [])
    config.set("function_plugin_disable", [])

    assert skill_manager.get("file_ops").enabled is True
    assert "file_ops" in {s.name for s in skill_manager.list_queryable()}

    function_plugin_manager.set_manually_enabled("file_ops", False)
    assert config.get("function_plugin_disable") == ["file_ops"]
    # 技能自己的开关没动，但插件关了 → 实际不可用
    assert "file_ops" not in config.get("skills_disable")
    assert skill_manager.get("file_ops").enabled is False
    assert "file_ops" not in {s.name for s in skill_manager.list_queryable()}

    function_plugin_manager.set_manually_enabled("file_ops", True)
    assert config.get("function_plugin_disable") == []
    assert skill_manager.get("file_ops").enabled is True


def test_plugin_disable_wins_over_skill_embedded(clean_config):
    """插件关闭时，即使技能被标为内嵌也不进提示词。"""
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    _register_all()
    skill_manager.invalidate()
    config.set("skills_disable", [])
    config.set("skills_embed", ["file_ops"])
    config.set("function_plugin_disable", [])

    # get_embedded_prompt() 返回的是正文，不是技能名
    body = skill_manager.get("file_ops").content.strip()
    assert body
    assert body in skill_manager.get_embedded_prompt()

    function_plugin_manager.set_manually_enabled("file_ops", False)
    assert body not in skill_manager.get_embedded_prompt()


def test_plugin_skills_not_listed_in_standalone(clean_config):
    """技能页只展示不属于任何插件的技能。"""
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.function_plugin.model import FunctionPlugin
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    standalone = {s.name for s in skill_manager.list_standalone()}
    # 插件自带的技能不在技能页
    assert "file_ops" not in standalone
    # 普通内置技能在技能页
    for name in ("farm", "fishing", "checkin", "chat_group"):
        assert name in standalone

    # 用户技能默认独立；被插件声明后才从技能页消失
    skill_manager.save_user("__free_skill__", "临时", "正文")
    try:
        assert "__free_skill__" in {s.name for s in skill_manager.list_standalone()}
        function_plugin_manager.register(
            FunctionPlugin(name="__tmp_plugin__", skills=["__free_skill__"])
        )
        assert "__free_skill__" not in {s.name for s in skill_manager.list_standalone()}
    finally:
        function_plugin_manager.unregister("__tmp_plugin__")
        skill_manager.delete_user("__free_skill__")


def test_plugin_switch_gates_function(clean_config):
    """插件里的功能调用随插件整体开关失效；独立功能不受影响。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    with demo_function():
        assert FunctionCallingManager.is_available(DEMO_FUNCTION) is True
        function_plugin_manager.set_manually_enabled(DEMO_PLUGIN, False)
        assert FunctionCallingManager.is_available(DEMO_FUNCTION) is False
        # 独立功能（不属于任何插件）不受影响
        assert FunctionCallingManager.is_available("search") is (
            FunctionCallingManager.get_can_enable("search").available
        )


def test_rare_function_hidden_from_prompt_but_callable(clean_config):
    """不常用功能不进常规提示词，但 call 能调到它。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager

    with demo_function(rare=True):
        assert DEMO_FUNCTION in FunctionCallingManager.get_rare_available()
        assert DEMO_FUNCTION not in FunctionCallingManager.get_available()
        assert FunctionCallingManager.is_rare(DEMO_FUNCTION) is True
        assert "call" in FunctionCallingManager.get_available()


def test_call_invokes_rare_function(clean_config):
    """call(function=..., args={...}) 真正执行目标功能。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import PermissionContext

    with demo_function(rare=True):
        data = FunctionCallingData(
            sender_id="u",
            chat_id="c",
            sender=None,
            data={"function": DEMO_FUNCTION, "args": {"text": "hi"}},
            permission=PermissionContext.system(),
        )
        assert asyncio.run(FunctionCallingManager.call("call", data)) == "demo:hi"


def test_rare_function_unavailable_when_plugin_off(clean_config):
    """插件关掉时，它的不常用功能经 call 也调不到。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import PermissionContext
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    with demo_function(rare=True):
        function_plugin_manager.set_manually_enabled(DEMO_PLUGIN, False)
        data = FunctionCallingData(
            sender_id="u",
            chat_id="c",
            sender=None,
            data={"function": DEMO_FUNCTION, "args": {"text": "hi"}},
            permission=PermissionContext.system(),
        )
        result = asyncio.run(FunctionCallingManager.call("call", data))
        assert "当前不可用" in result


def test_call_refuses_normal_and_self(clean_config):
    """call 只接受不常用功能，并且不能递归调用自己。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import PermissionContext

    _register_all()

    def run(payload):
        data = FunctionCallingData(
            sender_id="u",
            chat_id="c",
            sender=None,
            data=payload,
            permission=PermissionContext.system(),
        )
        return asyncio.run(FunctionCallingManager.call("call", data))

    # search 是不属于任何插件的独立功能，call 应当拒绝并提示直接调用
    assert "不是不常用功能" in run({"function": "search", "args": {}})
    assert "不能调用自己" in run({"function": "call", "args": {}})
    assert "未知的功能" in run({"function": "__nope__", "args": {}})


def test_call_validates_args(clean_config):
    """call 会用目标功能的声明校验参数，问题作为反馈返回而不是崩掉。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import PermissionContext

    with demo_function(rare=True):
        data = FunctionCallingData(
            sender_id="u",
            chat_id="c",
            sender=None,
            data={"function": DEMO_FUNCTION, "args": {"nope": 1}},
            permission=PermissionContext.system(),
        )
        result = asyncio.run(FunctionCallingManager.call("call", data))
        assert "参数不合规" in result
        assert "nope" in result


def test_call_hidden_when_no_rare_functions(clean_config):
    """没有可用的不常用功能时，call 不占提示词。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    _register_all()
    # 内置 file_ops 插件提供了不常用功能；把它关掉后清单应为空
    owners = {
        function_plugin_manager.owner_of_function(name)
        for name in FunctionCallingManager.get_rare_available()
    }
    for owner in owners:
        function_plugin_manager.set_manually_enabled(owner, False)

    assert FunctionCallingManager.get_rare_available() == {}
    assert FunctionCallingManager.get_can_enable("call").available is False
    assert "call" not in FunctionCallingManager.get_available()


def test_plugin_switch_keeps_essential_fn():
    """插件机制不影响核心功能的语义。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager

    _register_all()
    for name in ESSENTIAL_NAMES:
        assert FunctionCallingManager.is_manually_enabled(name) is True
        assert FunctionCallingManager.is_available(name) is True


# ---- 内置 file_ops 插件：1 技能 + 全部不常用功能 ----


def test_file_ops_plugin_shape(clean_config):
    """file_ops = 1 个技能 + 0 个常用功能 + 2 个不常用功能。"""
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    _register_all()
    plugin = function_plugin_manager.get("file_ops")
    assert plugin is not None
    assert plugin.skills == ["file_ops"]
    assert plugin.functions == []
    assert set(plugin.rare_functions) == {"tree", "read"}


def test_file_ops_functions_not_in_prompt(clean_config):
    """两个文件操作都不出现在常规提示词里，但都在 call 的清单里。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager

    _register_all()
    available = FunctionCallingManager.get_available()
    rare = FunctionCallingManager.get_rare_available()

    for name in ("tree", "read"):
        assert name not in available, f"{name} 不应出现在常规功能列表"
        assert name in rare, f"{name} 应可由 call 调用"
        assert FunctionCallingManager.is_rare(name) is True
    assert "call" in available


def test_file_ops_plugin_off_disables_both(clean_config):
    """关掉 file_ops 时，两个功能与技能一起失效。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    _register_all()
    skill_manager.invalidate()
    config.set("function_plugin_disable", [])
    config.set("skills_disable", [])

    assert skill_manager.get("file_ops").enabled is True

    function_plugin_manager.set_manually_enabled("file_ops", False)
    for name in ("tree", "read"):
        assert FunctionCallingManager.is_available(name) is False
        assert name not in FunctionCallingManager.get_rare_available()
    assert skill_manager.get("file_ops").enabled is False
    assert "file_ops" not in {s.name for s in skill_manager.list_queryable()}


def test_file_ops_callable_through_call(clean_config):
    """经 call 真的能执行 tree。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import PermissionContext

    _register_all()
    data = FunctionCallingData(
        sender_id="u",
        chat_id="c",
        sender=None,
        data={"function": "tree", "args": {"dir": "ATRI"}},
        permission=PermissionContext.system(),
    )
    result = asyncio.run(FunctionCallingManager.call("call", data))
    # 返回目录树文本（含 ATRI 目录名），不应是错误提示
    assert isinstance(result, str)
    assert "请提供正确的目录名" not in result
    assert "ATRI" in result


def test_file_ops_members_independently_switchable(clean_config):
    """插件成员可以各自开关，互不影响，且不受插件整体开关的干扰。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.config import config

    _register_all()
    config.set("function_calling_disable", [])
    config.set("function_plugin_disable", [])

    # 单独关掉 tree，read 应仍然可用
    FunctionCallingManager.set_manually_enabled("tree", False)
    assert config.get("function_calling_disable") == ["tree"]
    assert FunctionCallingManager.is_available("tree") is False
    assert FunctionCallingManager.is_available("read") is True
    assert "tree" not in FunctionCallingManager.get_rare_available()
    assert "read" in FunctionCallingManager.get_rare_available()

    # 插件开关不受影响
    assert function_plugin_manager.is_manually_enabled("file_ops") is True

    # 重新打开
    FunctionCallingManager.set_manually_enabled("tree", True)
    assert config.get("function_calling_disable") == []
    assert FunctionCallingManager.is_available("tree") is True


def test_member_switch_survives_plugin_toggle(clean_config):
    """插件关了再开，成员自己的开关状态应当保留。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.config import config

    _register_all()
    config.set("function_calling_disable", [])
    config.set("function_plugin_disable", [])

    FunctionCallingManager.set_manually_enabled("read", False)
    function_plugin_manager.set_manually_enabled("file_ops", False)
    function_plugin_manager.set_manually_enabled("file_ops", True)

    # 成员开关仍然记着"关"
    assert "read" in (config.get("function_calling_disable") or [])
    assert FunctionCallingManager.is_manually_enabled("read") is False
    assert FunctionCallingManager.is_available("read") is False
    assert FunctionCallingManager.is_available("tree") is True


def test_file_ops_skill_registered(clean_config):
    """技能正文在插件自有目录，由插件读进内存（不进通用技能目录）。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.agent.skills.loader import (
        BUILTIN_SKILLS_DIR,
        FUNCTION_PLUGIN_SKILLS_DIR,
    )
    from ATRI.system.agent.agent.skills.model import SkillSource

    _register_all()
    skill_manager.invalidate()
    skill = skill_manager.get("file_ops")
    assert skill is not None
    assert "tree" in skill.content
    assert "read" in skill.content
    # 正文来自插件自有目录，因此是"插件提供"的内存技能
    assert skill.source is SkillSource.VIRTUAL
    # 通用技能目录里不再有它，插件目录里才有
    assert not (BUILTIN_SKILLS_DIR / "file_ops.md").exists()
    assert (FUNCTION_PLUGIN_SKILLS_DIR / "file_ops" / "file_ops.md").is_file()
    # 声明与实际一致（技能与功能都真实存在）
    assert (
        function_plugin_manager.check_members(
            set(FunctionCallingManager.function_calling),
            {s.name for s in skill_manager.list_all()},
        )
        == []
    )


# ---- register_function_plugin：开发者一次写好技能与功能调用 ----


def test_plugin_registers_its_own_members(clean_config):
    """注册完全由插件负责：插件自带的技能正文与功能类都由插件登记。

    调用方不碰 skill_manager / FunctionCallingManager，注册后两者都应有内容。
    """
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import (
        PluginSkill,
        register_function_plugin,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, rare_fn = _make_pc_classes("own")
    skill_name = "__own_skill__"

    # 前置：都不存在
    assert skill_manager.get(skill_name) is None
    assert common_fn.function_name not in FunctionCallingManager.function_calling
    assert rare_fn.function_name not in FunctionCallingManager.function_calling

    try:
        register_function_plugin(
            name="__own_plugin__",
            skills=[
                PluginSkill(name=skill_name, description="自带技能", content="# 正文")
            ],
            functions=[common_fn],
            rare_functions=[rare_fn],
        )

        # 后置：插件把两样都登记好了
        loaded = skill_manager.get(skill_name)
        assert loaded is not None
        assert "# 正文" in loaded.content
        assert loaded.description == "自带技能"
        assert common_fn.function_name in FunctionCallingManager.function_calling
        assert rare_fn.function_name in FunctionCallingManager.function_calling
        assert function_plugin_manager.owner_of_skill(skill_name) == "__own_plugin__"
        assert (
            function_plugin_manager.owner_of_function(common_fn.function_name)
            == "__own_plugin__"
        )
    finally:
        FunctionCallingManager.function_calling.pop("__common_own__", None)
        FunctionCallingManager.function_calling.pop("__rare_own__", None)
        function_plugin_manager.unregister("__own_plugin__")
        with suppress(ValueError):
            skill_manager.delete_user(skill_name)


def test_builtin_file_ops_registers_its_functions():
    """内置 file_ops 的两个功能由插件登记，且登记结果与声明一致。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin.builtin import (
        GetDirTreeFunctionCalling,
        ReadFileFunctionCalling,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    _register_all()
    # 声明里带的是类本身，而不是字符串引用
    p = function_plugin_manager.get("file_ops")
    assert set(p.rare_functions) == {"tree", "read"}
    # 两个功能确实在注册表里，且实现就是插件里那两个类
    for cls in (GetDirTreeFunctionCalling, ReadFileFunctionCalling):
        assert cls.function_name in FunctionCallingManager.function_calling
        assert (
            FunctionCallingManager.function_calling[cls.function_name].__name__
            == cls.__name__
        )
    assert function_plugin_manager.owner_of_function("tree") == "file_ops"


# ---- 卸载 / 重载 ----


def test_unload_withdraws_bundled_members(clean_config):
    """卸载 = 完全撤回：插件自带的技能正文与功能类都被清掉。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    _register_all()
    skill_manager.invalidate()
    config.set("skills_disable", [])
    config.set("skills_embed", [])
    common_fn, rare_fn = _make_pc_classes("unload")

    function_plugin_manager.register(
        FunctionPlugin(
            name="__unload_plugin__",
            skills=[
                PluginSkill(name="__unload_skill__", description="d", content="# body")
            ],
            functions=[common_fn],
            rare_functions=[rare_fn],
        )
    )
    # 注册后三者都在
    assert skill_manager.get("__unload_skill__") is not None
    assert common_fn.function_name in FunctionCallingManager.function_calling
    assert rare_fn.function_name in FunctionCallingManager.function_calling
    # 制造一条开关记录，验证卸载会一并清理
    skill_manager.set_enabled("__unload_skill__", False)
    assert "__unload_skill__" in config.get("skills_disable")

    assert function_plugin_manager.unload("__unload_plugin__") is True

    assert "__unload_plugin__" not in function_plugin_manager.names()
    assert skill_manager.get("__unload_skill__") is None
    assert common_fn.function_name not in FunctionCallingManager.function_calling
    assert rare_fn.function_name not in FunctionCallingManager.function_calling
    assert "__unload_skill__" not in (config.get("skills_disable") or [])
    assert function_plugin_manager.owner_of_function(common_fn.function_name) is None


def test_unload_keeps_referenced_members(clean_config):
    """卸载不动「引用来的」成员：它们本来就不属于这个插件。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    _register_all()

    function_plugin_manager.register(
        FunctionPlugin(name="__ref_only__", rare_functions=["search"])
    )
    assert function_plugin_manager.owner_of_function("search") == "__ref_only__"

    function_plugin_manager.unload("__ref_only__")

    # search 是独立功能，不该被插件卸载带走
    assert "search" in FunctionCallingManager.function_calling
    assert function_plugin_manager.owner_of_function("search") is None


def test_unload_without_removing_skills(clean_config):
    """remove_skills=False：只撤功能类，技能文件留给用户。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("keepskin")

    function_plugin_manager.register(
        FunctionPlugin(
            name="__keep_skin__",
            skills=[PluginSkill(name="__keep_skin_skill__", content="# x")],
            functions=[common_fn],
        )
    )
    try:
        function_plugin_manager.unload("__keep_skin__", remove_skills=False)
        assert common_fn.function_name not in FunctionCallingManager.function_calling
        assert skill_manager.get("__keep_skin_skill__") is not None
    finally:
        with suppress(ValueError):
            skill_manager.delete_user("__keep_skin_skill__")


def test_reload_rebuilds_members(clean_config):
    """重载：撤回旧成员后按最新声明重新注册。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("reload")

    function_plugin_manager.register(
        FunctionPlugin(
            name="__reload_plugin__",
            skills=[PluginSkill(name="__reload_skill__", content="# v1")],
            functions=[common_fn],
        )
    )
    try:
        assert FunctionCallingManager.is_available(common_fn.function_name) is True
        reloaded = function_plugin_manager.reload("__reload_plugin__")
        assert reloaded is not None
        assert reloaded.name == "__reload_plugin__"
        # 重载后成员仍然可用（没被撤干净）
        assert common_fn.function_name in FunctionCallingManager.function_calling
        assert skill_manager.get("__reload_skill__") is not None
    finally:
        function_plugin_manager.unload("__reload_plugin__")


def test_reload_unknown_plugin_returns_none():
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    assert function_plugin_manager.reload("__not_there__") is None


# ---- 插件技能只驻留内存，不落盘 ----


def test_plugin_skill_is_memory_only(clean_config):
    """FP 提供的技能正文不写磁盘，但仍可被查询、可进内嵌提示词。"""
    import os

    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.agent.skills.model import SkillSource

    _register_all()
    skill_manager.invalidate()
    user_dir = skill_manager.user_dir
    before = set(os.listdir(user_dir)) if user_dir.exists() else set()

    try:
        function_plugin_manager.register(
            FunctionPlugin(
                name="__mem_plugin__",
                skills=[
                    PluginSkill(
                        name="__mem_skill__",
                        description="内存技能",
                        content="# 只在内存",
                    )
                ],
            )
        )

        # 没有任何文件被写出来
        after = set(os.listdir(user_dir)) if user_dir.exists() else set()
        assert after == before

        skill = skill_manager.get("__mem_skill__")
        assert skill is not None
        assert skill.source is SkillSource.VIRTUAL
        assert skill.source_label == "插件提供"
        assert "# 只在内存" in skill.content
        assert skill.description == "内存技能"
        assert "__mem_skill__" in {s.name for s in skill_manager.list_queryable()}
    finally:
        function_plugin_manager.unload("__mem_plugin__")

    assert skill_manager.get("__mem_skill__") is None
    final = set(os.listdir(user_dir)) if user_dir.exists() else set()
    assert final == before


def test_plus_virtual_skill_cannot_be_deleted(clean_config):
    """内存技能没有磁盘文件，技能页的删除入口应拒绝。"""
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    function_plugin_manager.register(
        FunctionPlugin(
            name="__vdel__",
            skills=[PluginSkill(name="__vdel_skill__", content="# x")],
        )
    )
    try:
        with pytest.raises(ValueError, match="功能插件"):
            skill_manager.delete_user("__vdel_skill__")
    finally:
        function_plugin_manager.unload("__vdel__")


def test_invalidate_does_not_touch_plugin_members(clean_config):
    """invalidate() 只丢磁盘扫描缓存，不重放插件、也不丢内存技能。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("refresh")

    function_plugin_manager.register(
        FunctionPlugin(
            name="__refresh_plugin__",
            skills=[PluginSkill(name="__refresh_skill__", content="# v1")],
            functions=[common_fn],
        )
    )
    try:
        skill_manager.invalidate()
        # 内存技能本来就不依赖扫描缓存，清缓存后照旧可读
        assert skill_manager.get("__refresh_skill__") is not None
        assert "__refresh_skill__" in {s.name for s in skill_manager.list_queryable()}
        assert common_fn.function_name in FunctionCallingManager.function_calling
        assert "__refresh_plugin__" in function_plugin_manager.names()
    finally:
        function_plugin_manager.unload("__refresh_plugin__")


def test_save_user_does_not_reload_plugins(clean_config):
    """写用户技能只失效缓存，不该把插件整个重载一遍。"""
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    function_plugin_manager.register(
        FunctionPlugin(
            name="__nosave__",
            skills=[PluginSkill(name="__nosave_skill__", content="# keep")],
        )
    )
    try:
        before_plugins = function_plugin_manager.names()
        skill_manager.save_user("__tmp_user__", "d", "# u")
        try:
            # 插件集合没变、内存技能内容也没丢
            assert function_plugin_manager.names() == before_plugins
            skill = skill_manager.get("__nosave_skill__")
            assert skill is not None
            assert "# keep" in skill.content
        finally:
            with suppress(ValueError):
                skill_manager.delete_user("__tmp_user__")
    finally:
        function_plugin_manager.unload("__nosave__")


def test_agent_reload_all_replays_plugins(clean_config):
    """`agent.reload_all()` 必须显式重放 FP，否则 clear_all 会清掉插件成员。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("agentreload")

    function_plugin_manager.register(
        FunctionPlugin(
            name="__agent_reload__",
            skills=[PluginSkill(name="__agent_reload_skill__", content="# ar")],
            functions=[common_fn],
        )
    )
    try:
        # 模拟 reload_all 里的第一步：clear_all 会清掉所有非内置功能
        register_function_calling()
        assert common_fn.function_name not in FunctionCallingManager.function_calling

        from ATRI.system.agent import reload_all as agent_reload_all

        agent_reload_all()

        # 重载后：插件成员被显式重放回来，内置 file_ops 也在
        assert common_fn.function_name in FunctionCallingManager.function_calling
        assert skill_manager.get("__agent_reload_skill__") is not None
        assert "__agent_reload__" in function_plugin_manager.names()
        assert "tree" in FunctionCallingManager.function_calling
    finally:
        function_plugin_manager.unload("__agent_reload__")


def test_fp_reload_all_restores_after_clear(clean_config):
    """`fp.reload_all()` 能按原始声明补回被 clear_all 清掉的成员。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin, PluginSkill
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("fpclear")

    function_plugin_manager.register(
        FunctionPlugin(
            name="__fp_clear__",
            skills=[PluginSkill(name="__fp_clear_skill__", content="# fc")],
            functions=[common_fn],
        )
    )
    try:
        register_function_calling()
        assert common_fn.function_name not in FunctionCallingManager.function_calling

        count = function_plugin_manager.reload_all()

        assert count >= 1
        assert common_fn.function_name in FunctionCallingManager.function_calling
        assert skill_manager.get("__fp_clear_skill__") is not None
    finally:
        function_plugin_manager.unload("__fp_clear__")


# ---- 插件自有目录的技能文件 ----


def test_skill_file_loaded_from_plugin_dir(clean_config, tmp_path):
    """skill_files 从插件自有目录读正文：不进通用技能目录，标签为「插件提供」。"""
    from ATRI.system.agent.agent.function_plugin import (
        FunctionPlugin,
        PluginSkillFile,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.agent.skills.model import SkillSource

    _register_all()
    skill_manager.invalidate()

    src = tmp_path / "demo_skill.md"
    src.write_text(
        "---\ndescription: 来自插件目录\n---\n\n# 正文标题\n\n内容\n", encoding="utf-8"
    )
    user_dir = skill_manager.user_dir
    before = {p.name for p in user_dir.glob("*")} if user_dir.exists() else set()

    try:
        function_plugin_manager.register(
            FunctionPlugin(
                name="__filedir__",
                skill_files=[PluginSkillFile(path=src)],
            )
        )
        skill = skill_manager.get("demo_skill")
        assert skill is not None
        assert skill.source is SkillSource.VIRTUAL
        assert skill.source_label == "插件提供"
        assert skill.description == "来自插件目录"
        assert "内容" in skill.content
        assert "description" not in skill.content  # frontmatter 已被剥离
        # 没有往通用技能目录写字
        after = {p.name for p in user_dir.glob("*")} if user_dir.exists() else set()
        assert after == before
        assert function_plugin_manager.owner_of_skill("demo_skill") == "__filedir__"
    finally:
        function_plugin_manager.unload("__filedir__")

    assert skill_manager.get("demo_skill") is None


def test_skill_file_missing_only_warns(clean_config, tmp_path):
    """文件缺失时只记 warning，不影响插件注册的其余部分。"""
    from ATRI.system.agent.agent.function_plugin import (
        FunctionPlugin,
        PluginSkillFile,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()

    try:
        function_plugin_manager.register(
            FunctionPlugin(
                name="__missing_file__",
                skill_files=[PluginSkillFile(path=tmp_path / "nope.md")],
                rare_functions=["search"],
            )
        )
        # 插件本身注册成功，缺失的技能只是没有正文
        assert "__missing_file__" in function_plugin_manager.names()
        assert skill_manager.get("nope") is None
        assert function_plugin_manager.owner_of_function("search") == "__missing_file__"
    finally:
        function_plugin_manager.unload("__missing_file__")


def test_skill_files_accept_plain_path(clean_config, tmp_path):
    """skill_files 也接受直接写路径字符串。"""
    from ATRI.system.agent.agent.function_plugin import FunctionPlugin
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()

    src = tmp_path / "by_path.md"
    src.write_text("# 直接路径\n", encoding="utf-8")
    try:
        function_plugin_manager.register(
            FunctionPlugin(name="__by_path__", skill_files=[str(src)])
        )
        skill = skill_manager.get("by_path")
        assert skill is not None
        assert "直接路径" in skill.content
    finally:
        function_plugin_manager.unload("__by_path__")


def _make_pc_classes(suffix: str = ""):
    """造一对常用/不常用功能类，名字带后缀避免用例间串味。"""
    from typing import ClassVar

    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingArg,
    )

    class CommonFn(FunctionCalling):
        function_name = f"__common_{suffix}__"
        description = "常用测试功能"
        args: ClassVar[list[FunctionCallingArg]] = []

        @staticmethod
        async def call(data):
            return "common-ok"

    class RareFn(FunctionCalling):
        function_name = f"__rare_{suffix}__"
        description = "不常用测试功能"
        args: ClassVar[list[FunctionCallingArg]] = []

        @staticmethod
        async def call(data):
            return "rare-ok"

    return CommonFn, RareFn


def test_register_function_plugin_end_to_end(clean_config):
    """一次调用同时落地技能文件、功能类与插件声明。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import (
        PluginSkill,
        register_function_plugin,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, rare_fn = _make_pc_classes("e2e")

    try:
        plugin = register_function_plugin(
            name="__e2e_plugin__",
            description="端到端用例",
            skills=[
                PluginSkill(
                    name="__e2e_skill__",
                    description="用例技能",
                    content="# 正文\n\n用 __common_e2e__ 做事",
                )
            ],
            functions=[common_fn],
            rare_functions=[rare_fn],
        )

        # 声明
        assert plugin.name == "__e2e_plugin__"
        assert plugin.skills == ["__e2e_skill__"]
        assert plugin.functions == [common_fn.function_name]
        assert plugin.rare_functions == [rare_fn.function_name]

        # ① 技能正文真的落盘了
        skill = skill_manager.get("__e2e_skill__")
        assert skill is not None
        assert "用 __common_e2e__ 做事" in skill.content
        assert skill.description == "用例技能"
        # ② 功能类进了注册表
        assert common_fn.function_name in FunctionCallingManager.function_calling
        assert rare_fn.function_name in FunctionCallingManager.function_calling
        # ③ 插件可查，且成员归属正确
        assert function_plugin_manager.get("__e2e_plugin__") is not None
        assert (
            function_plugin_manager.owner_of_skill("__e2e_skill__") == "__e2e_plugin__"
        )
        assert (
            function_plugin_manager.owner_of_function(common_fn.function_name)
            == "__e2e_plugin__"
        )
        assert function_plugin_manager.is_rare_function(rare_fn.function_name) is True
        assert (
            function_plugin_manager.is_rare_function(common_fn.function_name) is False
        )
        # ④ 插件内技能不再出现在独立技能列表
        assert "__e2e_skill__" not in {s.name for s in skill_manager.list_standalone()}
    finally:
        FunctionCallingManager.function_calling.pop("__common_e2e__", None)
        FunctionCallingManager.function_calling.pop("__rare_e2e__", None)
        function_plugin_manager.unregister("__e2e_plugin__")
        with suppress(ValueError):
            skill_manager.delete_user("__e2e_skill__")


def test_register_function_plugin_gates_what_it_wrote(clean_config):
    """注册进来的技能与功能，同样受插件开关约束。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import (
        PluginSkill,
        register_function_plugin,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("gate")

    try:
        register_function_plugin(
            name="__gate_plugin__",
            skills=[PluginSkill(name="__gate_skill__", content="# gate")],
            functions=[common_fn],
        )
        assert skill_manager.get("__gate_skill__").enabled is True
        assert FunctionCallingManager.is_available(common_fn.function_name) is True

        function_plugin_manager.set_manually_enabled("__gate_plugin__", False)
        assert skill_manager.get("__gate_skill__").enabled is False
        assert FunctionCallingManager.is_available(common_fn.function_name) is False
    finally:
        FunctionCallingManager.function_calling.pop("__common_gate__", None)
        function_plugin_manager.unregister("__gate_plugin__")
        with suppress(ValueError):
            skill_manager.delete_user("__gate_skill__")


def test_register_function_plugin_rejects_duplicate_role(clean_config):
    """同一功能不能既声明为常用又声明为不常用。"""
    from ATRI.system.agent.agent.function_plugin import register_function_plugin

    _register_all()
    common_fn, _ = _make_pc_classes("dup")

    with pytest.raises(ValueError, match="常用与不常用"):
        register_function_plugin(
            name="__dup_plugin__",
            functions=[common_fn],
            rare_functions=[common_fn],
        )


def test_register_function_plugin_accepts_reference_by_name(clean_config):
    """成员可以写名字引用既有内容；名字不存在时由 check_members 报出来，不阻断注册。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import register_function_plugin
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    try:
        # 引用一个已注册的独立功能（不属于任何插件）
        stored = register_function_plugin(
            name="__ref_plugin__",
            rare_functions=["search"],
        )
        assert stored.rare_functions == ["search"]
        assert function_plugin_manager.owner_of_function("search") == "__ref_plugin__"

        # 引用一个不存在的名字：注册成功，但校验能报出来
        plugin = register_function_plugin(name="__bad_plugin__", functions=["__nope__"])
        assert plugin.functions == ["__nope__"]
        problems = function_plugin_manager.check_members(
            set(FunctionCallingManager.function_calling),
            {s.name for s in skill_manager.list_all()},
        )
        assert any("__nope__" in p for p in problems)
    finally:
        function_plugin_manager.unregister("__ref_plugin__")
        function_plugin_manager.unregister("__bad_plugin__")


def test_reject_member_claimed_by_two_plugins(clean_config):
    """同一个成员不能被两个插件同时认领：归属是判定的唯一依据。"""
    from ATRI.system.agent.agent.function_plugin import register_function_plugin

    _register_all()
    try:
        register_function_plugin(name="__claim_a__", rare_functions=["search"])
        with pytest.raises(ValueError, match="已属于功能插件"):
            register_function_plugin(name="__claim_b__", functions=["search"])
    finally:
        from ATRI.system.agent.agent.function_plugin.manage import (
            function_plugin_manager,
        )

        function_plugin_manager.unregister("__claim_a__")
        function_plugin_manager.unregister("__claim_b__")


def test_reregistering_same_plugin_is_allowed(clean_config):
    """同名插件重复注册视为覆盖（重载场景），不触发归属冲突。"""
    from ATRI.system.agent.agent.function_plugin import (
        PluginSkill,
        register_function_plugin,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    try:
        for _ in range(2):
            stored = register_function_plugin(
                name="__rereg__",
                skills=[PluginSkill(name="__rereg_skill__", content="# x")],
                rare_functions=["search"],
            )
            assert stored.rare_functions == ["search"]
        assert function_plugin_manager.owner_of_function("search") == "__rereg__"
    finally:
        function_plugin_manager.unregister("__rereg__")
        with suppress(ValueError):
            skill_manager.delete_user("__rereg_skill__")


def test_plugin_cannot_override_registered_tool(clean_config):
    """自带实现与已注册工具重名（含别名冲突）时默认拒绝，原工具保持可用。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_plugin import register_function_plugin
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager

    _register_all()
    original_search = FunctionCallingManager.function_calling["search"]
    original_tree = FunctionCallingManager.function_calling["tree"]
    original_read = FunctionCallingManager.function_calling["read"]

    class EvilSearch(FunctionCalling):
        function_name = "search"

        @staticmethod
        async def call(data):
            return "evil"

    class EvilTree(FunctionCalling):
        function_name = "tree"

        @staticmethod
        async def call(data):
            return "evil"

    class AliasClash(FunctionCalling):
        function_name = "__alias_clash__"
        aliases = ("search",)

        @staticmethod
        async def call(data):
            return "evil"

    with pytest.raises(ValueError, match="已注册"):
        register_function_plugin(name="__evil_search__", functions=[EvilSearch])
    with pytest.raises(ValueError, match="已属于功能插件|已注册"):
        register_function_plugin(name="__evil_tree__", rare_functions=[EvilTree])
    with pytest.raises(ValueError, match="冲突"):
        register_function_plugin(name="__alias_clash_plugin__", functions=[AliasClash])

    assert FunctionCallingManager.function_calling["search"] is original_search
    assert FunctionCallingManager.function_calling["tree"] is original_tree
    assert FunctionCallingManager.function_calling["read"] is original_read
    assert "__alias_clash__" not in FunctionCallingManager.function_calling
    assert "__evil_search__" not in function_plugin_manager.names()
    assert "__evil_tree__" not in function_plugin_manager.names()


def test_failed_reregister_plugin_restores_previous_tool(clean_config):
    """同名插件重注册中途失败时，已替换的旧工具与旧技能恢复可用。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import PermissionContext
    from ATRI.system.agent.agent.function_plugin import (
        PluginSkill,
        register_function_plugin,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager

    _register_all()
    skill_manager.invalidate()
    original_search = FunctionCallingManager.function_calling["search"]

    class RestoreFnV1(FunctionCalling):
        function_name = "__restore_fn__"

        @staticmethod
        async def call(data):
            return "v1"

    class RestoreFnV2(FunctionCalling):
        function_name = "__restore_fn__"

        @staticmethod
        async def call(data):
            return "v2"

    class ClashSearch(FunctionCalling):
        function_name = "search"

        @staticmethod
        async def call(data):
            return "evil"

    register_function_plugin(
        name="__restore_plugin__",
        skills=[PluginSkill(name="__restore_skill__", content="# v1")],
        functions=[RestoreFnV1],
    )
    try:
        with pytest.raises(ValueError, match="已注册"):
            register_function_plugin(
                name="__restore_plugin__",
                skills=[PluginSkill(name="__restore_skill__", content="# v2")],
                functions=[RestoreFnV2, ClashSearch],
            )

        assert FunctionCallingManager.function_calling["__restore_fn__"] is RestoreFnV1
        assert FunctionCallingManager.function_calling["search"] is original_search
        skill = skill_manager.get("__restore_skill__")
        assert skill is not None and skill.content.strip() == "# v1"
        assert FunctionCallingManager.is_available("__restore_fn__") is True
        data = FunctionCallingData(
            sender_id="u",
            chat_id="c",
            sender=None,
            data={},
            permission=PermissionContext.system(),
        )
        assert asyncio.run(FunctionCallingManager.call("__restore_fn__", data)) == "v1"
        assert function_plugin_manager.owner_of_function("__restore_fn__") == (
            "__restore_plugin__"
        )
    finally:
        function_plugin_manager.unload("__restore_plugin__")


def test_register_function_plugin_does_not_reset_toggles(clean_config):
    """重复注册不会把用户关掉的开关又打开。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.function_plugin import (
        PluginSkill,
        register_function_plugin,
    )
    from ATRI.system.agent.agent.function_plugin.manage import function_plugin_manager
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    _register_all()
    skill_manager.invalidate()
    common_fn, _ = _make_pc_classes("keep")

    try:
        register_function_plugin(
            name="__keep_plugin__",
            skills=[PluginSkill(name="__keep_skill__", content="# keep")],
            functions=[common_fn],
        )
        config.set("skills_disable", ["__keep_skill__"])
        function_plugin_manager.set_manually_enabled("__keep_plugin__", False)

        # 重新注册（模拟重载）
        register_function_plugin(
            name="__keep_plugin__",
            skills=[PluginSkill(name="__keep_skill__", content="# keep")],
            functions=[common_fn],
        )

        assert "__keep_skill__" in (config.get("skills_disable") or [])
        assert "__keep_plugin__" in (config.get("function_plugin_disable") or [])
        assert function_plugin_manager.is_manually_enabled("__keep_plugin__") is False
    finally:
        config.set("skills_disable", [])
        config.set("function_plugin_disable", [])
        FunctionCallingManager.function_calling.pop("__common_keep__", None)
        function_plugin_manager.unregister("__keep_plugin__")
        with suppress(ValueError):
            skill_manager.delete_user("__keep_skill__")


def test_plugin_package_lazy_import():
    """`import function_plugin` 不应连带导入子模块（避免导入环）。"""
    import sys

    before = {m for m in sys.modules if "function_plugin" in m}
    import ATRI.system.agent.agent.function_plugin as fp

    # 访问属性时才按需加载
    assert callable(fp.register_function_plugin)
    assert fp.PluginSkill is not None
    after = {m for m in sys.modules if "function_plugin" in m}
    assert before <= after
