"""调用名简化与旧名别名（计划 3.2）。

旧名必须继续可调用，但提示词、权限、开关与回填只用规范名。
"""

import asyncio

import pytest

from ATRI.system.agent.agent.function_calling import (
    FunctionCallingData,
    FunctionCallingManager,
    register_function_calling,
)
from ATRI.system.agent.agent.function_permission import (
    PermissionContext,
    PermissionLevel,
    PermissionResolver,
)
from ATRI.system.agent.config import config


@pytest.fixture(autouse=True)
def _registered():
    register_function_calling()


def test_alias_resolves_to_canonical():
    assert FunctionCallingManager.resolve_name("send_message") == "say"
    assert FunctionCallingManager.resolve_name("relation_query") == "rel_get"
    assert FunctionCallingManager.resolve_name("get_dir_tree") == "tree"
    assert FunctionCallingManager.resolve_name("say") == "say"

    # 注册表只存规范名，旧名只在别名索引里
    assert "say" in FunctionCallingManager.function_calling
    assert "send_message" not in FunctionCallingManager.function_calling
    assert FunctionCallingManager.alias_index["send_message"] == "say"


def test_available_uses_only_new_names():
    names = set(FunctionCallingManager.get_available())
    assert {"say", "md", "love", "rel_set", "remind", "tasks"} <= names
    assert not (
        {
            "send_message",
            "send_md_message",
            "send_face",
            "love_change",
            "relation_set",
            "schedule_task",
            "list_tasks",
        }
        & names
    )


def test_old_name_call_executes():
    data = FunctionCallingData(sender_id="", chat_id="", sender=None, data={})
    result = asyncio.run(FunctionCallingManager.call("list_skills", data))
    assert isinstance(result, str)


def test_old_name_permission_rule_still_applies(monkeypatch):
    ctx = PermissionContext(user_id="1", level=PermissionLevel.USER)
    monkeypatch.setitem(
        config._data,
        "permission_users",
        {"1": {"deny": ["relation_query"]}},
    )

    # 旧名写在权限配置里，规范名也必须被禁止
    denied = PermissionResolver.check("rel_get", ctx)
    assert denied.allowed is False
    assert "个人禁止" in denied.reason

    # 求值结果使用规范名（tree 仍是 bot 作用域，普通用户不可用）
    decision = PermissionResolver.check("get_dir_tree", ctx)
    assert decision.allowed is False
    assert decision.function == "tree"


def test_switch_old_name_writes_canonical(monkeypatch):
    monkeypatch.setitem(config._data, "function_calling_disable", [])

    FunctionCallingManager.set_manually_enabled("get_dir_tree", False)
    assert config.get("function_calling_disable") == ["tree"]
    assert FunctionCallingManager.is_manually_enabled("tree") is False
    assert FunctionCallingManager.is_manually_enabled("get_dir_tree") is False

    FunctionCallingManager.set_manually_enabled("get_dir_tree", True)
    assert config.get("function_calling_disable") == []


def test_alias_only_logged_once(monkeypatch):
    messages: list[str] = []
    monkeypatch.setattr(
        "ATRI.system.agent.agent.function_calling.log.debug",
        lambda message: messages.append(str(message)),
    )
    FunctionCallingManager._alias_warned.clear()

    assert FunctionCallingManager.resolve_name("send_message") == "say"
    assert FunctionCallingManager.resolve_name("send_message") == "say"
    assert sum("旧名" in message for message in messages) == 1


def test_call_function_resolves_alias():
    from ATRI.system.agent.agent.function_plugin.builtin import (
        register_builtin_function_plugins,
    )

    register_builtin_function_plugins()
    data = FunctionCallingData(
        sender_id="",
        chat_id="",
        sender=None,
        data={"function": "get_dir_tree", "args": {"dir": "ATRI"}},
    )
    result = asyncio.run(FunctionCallingManager.call("call", data))
    assert "ATRI" in result


def test_plugin_declaration_old_name_normalized():
    from ATRI.system.agent.agent.function_plugin.model import FunctionPlugin

    plugin = FunctionPlugin(name="__alias_demo__", functions=["get_service_list"])
    assert plugin.all_functions == ["services"]
