import asyncio

import pytest


def test_manual_switch_persists():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config

    register_function_calling()
    assert "tree" in FunctionCallingManager.function_calling
    try:
        assert FunctionCallingManager.is_manually_enabled("tree") is True

        FunctionCallingManager.set_manually_enabled("tree", False)
        assert config.get("function_calling_disable") == ["tree"]
        assert FunctionCallingManager.is_manually_enabled("tree") is False
        assert FunctionCallingManager.is_available("tree") is False
        assert "tree" not in FunctionCallingManager.get_available()
        # 注册表本身不受影响：功能依然注册，只是不可用
        assert "tree" in FunctionCallingManager.function_calling

        FunctionCallingManager.set_manually_enabled("tree", True)
        assert config.get("function_calling_disable") == []
        assert FunctionCallingManager.is_available("tree") is True
    finally:
        FunctionCallingManager.set_manually_enabled("tree", True)


def test_call_raises_when_unavailable():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        FunctionCallingUnavailableError,
        register_function_calling,
    )

    register_function_calling()
    data = FunctionCallingData(
        sender_id="", chat_id="", sender=None, data={"dir": "errors"}
    )
    FunctionCallingManager.set_manually_enabled("tree", False)
    try:
        with pytest.raises(FunctionCallingUnavailableError):
            asyncio.run(FunctionCallingManager.call("tree", data))
    finally:
        FunctionCallingManager.set_manually_enabled("tree", True)

    # 未注册的功能仍然抛 KeyError，语义不变
    with pytest.raises(KeyError):
        asyncio.run(FunctionCallingManager.call("__not_registered__", data))


def test_get_available_keeps_registration_order():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    available = FunctionCallingManager.get_available()
    # get_available() 只含"可用且非不常用"的功能，顺序必须与注册顺序一致
    registered = [
        name
        for name in FunctionCallingManager.function_calling
        if FunctionCallingManager.is_available(name)
        and not FunctionCallingManager.is_rare(name)
        and not getattr(
            FunctionCallingManager.function_calling[name], "prompt_hidden", False
        )
    ]
    assert list(available) == registered


def test_can_enable_reasons():
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.llm import llm_manager

    tool_check = FunctionCallingManager.get_can_enable("profile")
    assert tool_check.available is llm_manager.has_slot("profile")

    # 记忆检索没有向量模型也能用（退回关键词），只提示精度损失。
    embedding_check = FunctionCallingManager.get_can_enable("recall")
    assert embedding_check.available is True
    if not llm_manager.has_slot("embedding"):
        assert embedding_check.reason == "未配置向量模型，使用关键词检索"

    if not tool_check.available:
        assert tool_check.reason == "未配置画像模型"

    # 无覆写的功能默认可用
    assert FunctionCallingManager.get_can_enable("tree").available is True


def test_face_requires_onebot_sender():
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager
    from ATRI.system.agent.agent.sender import ChatSender, OneBotChatSender

    assert FunctionCallingManager.is_available("face", None, "") is False
    # 其他适配器的 sender 也不可用
    assert FunctionCallingManager.is_available("face", ChatSender(), "1") is False
    assert (
        FunctionCallingManager.is_available(
            "face", OneBotChatSender.__new__(OneBotChatSender), "1"
        )
        is True
    )


def test_third_party_subclass_without_overrides():
    """不覆写新方法的外部子类必须仍能注册并可用（向后兼容硬要求）。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingData,
        FunctionCallingManager,
    )

    class LegacyFunctionCalling(FunctionCalling):
        function_name = "__legacy_test__"
        description = "legacy"

        @staticmethod
        async def call(data: FunctionCallingData):
            return "ok"

    FunctionCallingManager.register(LegacyFunctionCalling)
    try:
        assert FunctionCallingManager.is_available("__legacy_test__") is True
        result = asyncio.run(
            FunctionCallingManager.call(
                "__legacy_test__",
                FunctionCallingData(sender_id="", chat_id="", sender=None, data={}),
            )
        )
        assert result == "ok"
    finally:
        FunctionCallingManager.function_calling.pop("__legacy_test__", None)


def test_skill_function_calling_registered():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    assert "skills" in FunctionCallingManager.function_calling
    assert "skill" in FunctionCallingManager.function_calling
    assert FunctionCallingManager.get_can_enable("skills").available is True
    assert FunctionCallingManager.get_can_enable("skill").available is True


def test_switches_survive_reregister_and_reload():
    """§8-2：手动开关状态不因重新注册 / reload_all 而丢失。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config

    register_function_calling()
    FunctionCallingManager.set_manually_enabled("tree", False)
    try:
        # 重新注册（clear_all + register）后，禁用的名字依然来自配置而非注册表
        register_function_calling()
        assert "tree" in FunctionCallingManager.function_calling
        assert FunctionCallingManager.is_manually_enabled("tree") is False
        assert FunctionCallingManager.is_available("tree") is False
        assert "tree" not in FunctionCallingManager.get_available()

        from ATRI.system.agent import reload_all

        reload_all()
        assert FunctionCallingManager.is_manually_enabled("tree") is False
        assert "tree" not in FunctionCallingManager.get_available()
        assert config.get("function_calling_disable") == ["tree"]
    finally:
        FunctionCallingManager.set_manually_enabled("tree", True)


def test_disabled_function_absent_from_prompt_and_do_action():
    """§8-1：手动关闭的功能既不出现在提示词里，do_action 也给出不可用反馈。

    用 `services`（普通功能）而不是 `tree`：后者属于 `file_ops`
    功能插件的不常用功能（rare），**无论开关如何都不进常规提示词**，
    拿它断言「启用后出现」会永远失败。
    """
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.brain.thinking import ThinkingModel

    target = "services"
    register_function_calling()
    assert target in FunctionCallingManager.function_calling
    assert FunctionCallingManager.is_rare(target) is False

    FunctionCallingManager.set_manually_enabled(target, False)
    try:
        prompt = ThinkingModel.get_function_prompt(
            FunctionCallingManager.get_available(None, "")
        )
        assert target not in prompt
        # 其他功能仍在
        assert "say" in prompt
    finally:
        FunctionCallingManager.set_manually_enabled(target, True)

    prompt = ThinkingModel.get_function_prompt(
        FunctionCallingManager.get_available(None, "")
    )
    assert target in prompt


def test_rare_functions_never_enter_regular_prompt():
    """rare（不常用）功能无论是否手动关闭，都不进常规提示词，只能经 call 调用。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.brain.thinking import ThinkingModel

    register_function_calling()
    rare = "tree"
    assert FunctionCallingManager.is_rare(rare) is True
    assert FunctionCallingManager.is_available(rare) is True

    prompt = ThinkingModel.get_function_prompt(
        FunctionCallingManager.get_available(None, "")
    )
    assert rare not in prompt
    # 但仍可经 call 使用
    assert rare in FunctionCallingManager.get_rare_available(None, "")


@pytest.mark.asyncio
async def test_do_action_reports_unavailable_and_unknown():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.brain.thinking import ThinkingModel

    register_function_calling()
    # search 是不属于任何插件、且非不常用的普通功能，适合验证"手动关闭"分支
    FunctionCallingManager.set_manually_enabled("search", False)
    try:
        back, keep_thinking = await ThinkingModel.do_action(
            [{"function": "search", "args": {"query": "x"}, "line": 1}],
            "user",
            "chat",
            None,
            None,
        )
        assert len(back) == 1
        assert back[0].startswith("功能 search 当前不可用：")
        # 原因可能是"已被关闭"（手动）或环境原因（如未启用联网搜索）
        assert back[0].strip() != "功能 search 当前不可用："
        assert keep_thinking is True
    finally:
        FunctionCallingManager.set_manually_enabled("search", True)

    # 未注册的功能仍然报"未知的调用功能"，并附上可用清单供模型重写
    back, keep_thinking = await ThinkingModel.do_action(
        [{"function": "__nope__", "args": {}, "line": 1}], "user", "chat", None, None
    )
    assert len(back) == 1
    assert back[0].startswith("未知的调用功能:__nope__")
    assert keep_thinking is True


@pytest.mark.asyncio
async def test_do_action_environment_unavailable_uses_reason():
    """环境不可用（而非手动关闭）时，原因文案来自 can_enable().reason。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.brain.thinking import ThinkingModel
    from ATRI.system.agent.llm import llm_manager

    register_function_calling()
    check = FunctionCallingManager.get_can_enable("profile")
    if check.available:
        pytest.skip("当前环境已配置 TOOL 模型，无法触发环境不可用分支")

    back, keep_thinking = await ThinkingModel.do_action(
        [{"function": "profile", "args": {}, "line": 1}],
        "user",
        "chat",
        None,
        None,
    )
    assert back == ["功能 profile 当前不可用：未配置画像模型"]
    assert keep_thinking is True
    assert llm_manager.has_slot("profile") is False


ESSENTIAL_NAMES = ("say",)


def test_essential_functions_cannot_be_disabled():
    """say 是核心功能：恒可用、拒绝关闭、不写入禁用列表。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingEssentialError,
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config

    register_function_calling()
    previous = list(config.get("function_calling_disable") or [])
    try:
        config.set("function_calling_disable", [])
        for name in ESSENTIAL_NAMES:
            assert FunctionCallingManager.is_essential(name) is True
            assert FunctionCallingManager.is_manually_enabled(name) is True
            assert FunctionCallingManager.is_available(name) is True
            assert name in FunctionCallingManager.get_available()

            with pytest.raises(FunctionCallingEssentialError):
                FunctionCallingManager.set_manually_enabled(name, False)

            # 关闭失败后配置与状态都不应改变
            assert config.get("function_calling_disable") == []
            assert FunctionCallingManager.is_manually_enabled(name) is True
    finally:
        config.set("function_calling_disable", previous)


def test_essential_names_are_dropped_from_existing_config():
    """历史配置里残留的核心功能名会在注册时被清掉，避免"关了却仍生效"的矛盾状态。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config

    previous = list(config.get("function_calling_disable") or [])
    try:
        config.set("function_calling_disable", ["say", "tree"])
        register_function_calling()
        # 只清核心功能，普通功能的开关照旧保留
        assert config.get("function_calling_disable") == ["tree"]
        assert FunctionCallingManager.is_manually_enabled("tree") is False
        for name in ESSENTIAL_NAMES:
            assert FunctionCallingManager.is_manually_enabled(name) is True
    finally:
        config.set("function_calling_disable", previous)


def test_essential_flag_only_on_declared_functions():
    """核心标记只来自 `essential = True`，未注册/未声明的功能都不受影响。"""
    from ATRI.system.agent.agent.function_calling import FunctionCallingManager

    assert FunctionCallingManager.is_essential("tree") is False
    assert FunctionCallingManager.is_essential("__not_registered__") is False
