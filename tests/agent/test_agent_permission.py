"""三级权限求值（计划 3.1）。

权限只守框架边界；默认权限由功能自己的 ``scope`` 声明，
``permission`` / ``permission_users`` 只记录覆盖项。
"""

from typing import ClassVar

import pytest

from ATRI.system.agent.agent.function_calling import (
    FunctionCalling,
    FunctionCallingData,
    FunctionCallingManager,
    register_function_calling,
)
from ATRI.system.agent.agent.function_permission import (
    FunctionScope,
    PermissionContext,
    PermissionLevel,
    PermissionResolver,
)
from ATRI.system.agent.config import config
from ATRI.system.agent.permission_defaults import DEFAULT_PERMISSION_OVERRIDES


def _ctx(level: PermissionLevel, user_id: str = "") -> PermissionContext:
    return PermissionContext(user_id=user_id, level=level)


@pytest.fixture(autouse=True)
def _registered():
    register_function_calling()


def _set_level(monkeypatch, level: PermissionLevel, **values):
    overrides = {
        key: dict(value) for key, value in DEFAULT_PERMISSION_OVERRIDES.items()
    }
    overrides[level.value].update(values)
    monkeypatch.setitem(config._data, "permission", overrides)


def _demo(name: str, scope_value: FunctionScope):
    class Demo(FunctionCalling):
        function_name = name
        scope = scope_value
        description = "demo"

    FunctionCallingManager.register(Demo)
    return Demo


def test_level_capability_matrix():
    _demo("__demo_group__", FunctionScope.GROUP)
    try:
        user = _ctx(PermissionLevel.USER)
        admin = _ctx(PermissionLevel.ADMIN)
        master = _ctx(PermissionLevel.MASTER)
        system = PermissionContext.system()

        # chat 作用域：三级都可用
        for ctx in (user, admin, master, system):
            assert PermissionResolver.check("say", ctx).allowed is True

        # group 作用域：user 不可用，admin / master / system 可用
        assert PermissionResolver.check("__demo_group__", user).allowed is False
        assert PermissionResolver.check("__demo_group__", admin).allowed is True
        assert PermissionResolver.check("__demo_group__", master).allowed is True
        assert PermissionResolver.check("__demo_group__", system).allowed is True

        # bot 作用域：只有 master / system 可用
        _demo("__demo_bot__", FunctionScope.BOT)
        assert PermissionResolver.check("__demo_bot__", user).allowed is False
        assert PermissionResolver.check("__demo_bot__", admin).allowed is False
        assert PermissionResolver.check("__demo_bot__", master).allowed is True
        assert PermissionResolver.check("__demo_bot__", system).allowed is True
    finally:
        FunctionCallingManager.function_calling.pop("__demo_group__", None)
        FunctionCallingManager.function_calling.pop("__demo_bot__", None)


def test_default_comes_from_function_scope():
    # 配置表默认只有显示名，没有按等级列出的功能清单
    for level in ("master", "admin", "user"):
        item = DEFAULT_PERMISSION_OVERRIDES[level]
        assert item["allow"] == []
        assert item["deny"] == []

    user = _ctx(PermissionLevel.USER)

    # 亚托莉自己的生活/记忆/日程：默认 chat，普通用户也能用
    for name in (
        "say",
        "feel",
        "love",
        "rel_set",
        "rel_get",
        "user",
        "alias",
        "profile",
        "remind",
        "tasks",
        "untask",
        "remember",
        "self_note",
        "recall",
        "reinforce",
        "skills",
        "skill",
        "search",
        "services",
        "service",
        "command",
        "call",
    ):
        assert PermissionResolver.check(name, user).allowed is True, name

    # 文件自查这类框架能力默认 bot，普通用户不可用
    for name in (
        "tree",
        "read",
    ):
        assert PermissionResolver.check(name, user).allowed is False, name


def test_admin_denied_bot_reason():
    _demo("__demo_bot__", FunctionScope.BOT)
    try:
        decision = PermissionResolver.check("__demo_bot__", _ctx(PermissionLevel.ADMIN))
        assert decision.allowed is False
        assert decision.reason == "管理不能使用 bot 全局功能"
    finally:
        FunctionCallingManager.function_calling.pop("__demo_bot__", None)


def test_user_denied_group_reason():
    _demo("__demo_group__", FunctionScope.GROUP)
    try:
        decision = PermissionResolver.check(
            "__demo_group__", _ctx(PermissionLevel.USER)
        )
        assert decision.allowed is False
        assert decision.reason == "用户只能正常聊天"
    finally:
        FunctionCallingManager.function_calling.pop("__demo_group__", None)


def test_unknown_user_defaults_to_user(monkeypatch):
    monkeypatch.setattr(
        "ATRI.system.agent.agent.function_permission.is_master_user",
        lambda _uid: False,
    )
    assert PermissionResolver.resolve_level("__nobody__") is PermissionLevel.USER


def test_personal_deny_and_allow(monkeypatch):
    monkeypatch.setitem(
        config._data,
        "permission_users",
        {
            "1": {"deny": ["feel"]},
            "2": {"allow": ["tree"]},
        },
    )
    denied = PermissionResolver.check("feel", _ctx(PermissionLevel.USER, "1"))
    assert denied.allowed is False
    assert "个人禁止" in denied.reason

    # 个人 allow 不能越过能力上限：user 依然不能用 bot 作用域的 tree
    escalated = PermissionResolver.check("tree", _ctx(PermissionLevel.USER, "2"))
    assert escalated.allowed is False
    assert escalated.reason == "用户只能正常聊天"


def test_personal_allow_overrides_level_deny(monkeypatch):
    _set_level(monkeypatch, PermissionLevel.USER, deny=["feel"])
    monkeypatch.setitem(
        config._data,
        "permission_users",
        {"1": {"allow": ["feel"]}},
    )

    assert (
        PermissionResolver.check("feel", _ctx(PermissionLevel.USER, "1")).allowed
        is True
    )
    denied = PermissionResolver.check("feel", _ctx(PermissionLevel.USER, "2"))
    assert denied.allowed is False
    assert "等级禁止" in denied.reason


def test_downgrade_to_only_lowers(monkeypatch):
    _demo("__demo_group__", FunctionScope.GROUP)
    try:
        monkeypatch.setitem(
            config._data,
            "permission_users",
            {"3": {"downgrade_to": "user"}},
        )
        decision = PermissionResolver.check(
            "__demo_group__", _ctx(PermissionLevel.ADMIN, "3")
        )
        assert decision.allowed is False
        assert decision.level is PermissionLevel.USER

        # 反向提权被忽略
        monkeypatch.setitem(
            config._data,
            "permission_users",
            {"4": {"downgrade_to": "admin"}},
        )
        decision = PermissionResolver.check(
            "__demo_group__", _ctx(PermissionLevel.USER, "4")
        )
        assert decision.allowed is False
        assert decision.level is PermissionLevel.USER
    finally:
        FunctionCallingManager.function_calling.pop("__demo_group__", None)


def test_deny_beats_allow_and_wildcards(monkeypatch):
    _set_level(
        monkeypatch,
        PermissionLevel.USER,
        allow=["*"],
        deny=["feel", "demo.*"],
    )
    _demo("demo.one", FunctionScope.CHAT)
    try:
        ctx = _ctx(PermissionLevel.USER)
        denied = PermissionResolver.check("feel", ctx)
        assert denied.allowed is False
        assert "等级禁止" in denied.reason

        wildcard = PermissionResolver.check("demo.one", ctx)
        assert wildcard.allowed is False
        assert wildcard.pattern == "demo.*"
    finally:
        FunctionCallingManager.function_calling.pop("demo.one", None)


def test_essential_and_global_disable(monkeypatch):
    monkeypatch.setitem(
        config._data,
        "function_calling_disable",
        ["say", "tree"],
    )
    ctx = _ctx(PermissionLevel.USER)
    assert PermissionResolver.check("say", ctx).allowed is True

    disabled = PermissionResolver.check("tree", ctx)
    assert disabled.allowed is False
    assert disabled.reason == "全局禁用"


def test_prompt_hides_forbidden_functions():
    available = FunctionCallingManager.get_available(
        permission=_ctx(PermissionLevel.USER)
    )
    assert "say" in available
    assert "love" in available
    assert "remind" in available
    assert "user" in available
    # 只读查询类对所有等级开放
    assert "services" in available
    assert "tree" not in available


def test_explain_contains_chain():
    _demo("__demo_bot__", FunctionScope.BOT)
    try:
        text = PermissionResolver.explain("__demo_bot__", _ctx(PermissionLevel.ADMIN))
        assert "功能 __demo_bot__" in text
        assert "等级 admin" in text
        assert "作用域 bot" in text
        assert "管理不能使用 bot 全局功能" in text
    finally:
        FunctionCallingManager.function_calling.pop("__demo_bot__", None)


def test_permission_denied_telemetry(monkeypatch):
    from ATRI.system.agent.agent.telemetry import telemetry

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        telemetry, "record", lambda event, **fields: events.append((event, fields))
    )

    _demo("__demo_bot__", FunctionScope.BOT)
    try:
        ctx = _ctx(PermissionLevel.ADMIN)
        decision = PermissionResolver.check("__demo_bot__", ctx)
        assert decision.allowed is False
        assert events and events[0][0] == "permission_denied"
        assert events[0][1]["function"] == "__demo_bot__"
        assert events[0][1]["level"] == "admin"
        assert events[0][1]["scope"] == "bot"

        # explain / 预览不应污染埋点
        events.clear()
        PermissionResolver.check("__demo_bot__", ctx, record=False)
        assert events == []
    finally:
        FunctionCallingManager.function_calling.pop("__demo_bot__", None)


def test_action_scope_machinery():
    class DemoAction(FunctionCalling):
        function_name = "__demo_action__"
        scope = FunctionScope.CHAT
        scope_by_action: ClassVar[dict[str, FunctionScope]] = {
            "write": FunctionScope.GROUP
        }
        description = "demo"

        @classmethod
        def action_for(cls, data: FunctionCallingData) -> str:
            return str(data.data.get("mode") or "")

    FunctionCallingManager.register(DemoAction)
    try:
        user = _ctx(PermissionLevel.USER)
        assert PermissionResolver.check("__demo_action__", user, "read").allowed is True
        denied = PermissionResolver.check("__demo_action__", user, "write")
        assert denied.allowed is False
        assert denied.reason == "用户只能正常聊天"

        data = FunctionCallingData(
            sender_id="1",
            chat_id="9",
            sender=None,
            data={"mode": "write"},
            permission=user,
        )
        assert FunctionCallingManager.action_for("__demo_action__", data) == "write"
    finally:
        FunctionCallingManager.function_calling.pop("__demo_action__", None)
