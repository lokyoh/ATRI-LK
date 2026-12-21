"""services / service / command / call 的默认权限。"""

import pytest

from ATRI.system.agent.agent.function_calling import (
    FunctionCallingManager,
    register_function_calling,
)
from ATRI.system.agent.agent.function_permission import (
    FunctionScope,
    PermissionContext,
    PermissionLevel,
    PermissionResolver,
)


@pytest.fixture(autouse=True)
def _registered():
    register_function_calling()


@pytest.mark.parametrize("name", ["services", "service", "command", "call"])
@pytest.mark.parametrize(
    "level",
    [PermissionLevel.MASTER, PermissionLevel.ADMIN, PermissionLevel.USER],
)
def test_query_and_call_open_to_all_levels(name, level):
    """只读查询与 call 对所有人开放；被调用功能自己决定能不能用。"""
    ctx = PermissionContext(user_id="1", level=level)

    assert PermissionResolver.check(name, ctx).allowed is True


@pytest.mark.parametrize("name", ["services", "service", "command", "call"])
def test_scopes_are_chat(name):
    func = FunctionCallingManager.function_calling[name]

    assert func.scope is FunctionScope.CHAT


def test_call_defers_to_target_function():
    """call 本身放行，但目标功能仍按自己的作用域被判。"""
    ctx = PermissionContext(user_id="1", level=PermissionLevel.USER)

    class _Target:
        function_name = "__bot_only_target__"
        scope = FunctionScope.BOT
        description = "demo"

    FunctionCallingManager.register(_Target)
    try:
        assert PermissionResolver.check("call", ctx).allowed is True
        assert PermissionResolver.check("__bot_only_target__", ctx).allowed is False
        assert (
            FunctionCallingManager.availability(
                "__bot_only_target__", permission=ctx, record=False
            ).available
            is False
        )
    finally:
        FunctionCallingManager.unregister("__bot_only_target__")
        register_function_calling()
