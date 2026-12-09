"""阶段 1：鉴权流水线 v1。

覆盖：

- 全局状态 / 机器人状态 / 服务配置三类拦截与 reason code；
- 固定判定顺序（全局 → 机器人 → 服务）；
- 主人绕过 BotStatus 用户黑名单的现有语义；
- 设置总开关；
- 追踪缓冲。
"""

import asyncio

import pytest
from nonebot.exception import IgnoredException

from ATRI.auth import policy
from ATRI.auth.reason import BlockReason
from ATRI.auth.snapshot import AuthSnapshot
from ATRI.auth.trace import trace_buffer


class FakeBot:
    self_id = "10000"


class FakeMatcher:
    def __init__(self, service_name=None):
        self.service_name = service_name
        self.module_name = service_name or "probe"


class FakeEvent:
    def __init__(self, user_id="", group_id=""):
        self.user_id = user_id
        self.group_id = group_id


def _qq_group_event():
    from nonebot.adapters.qq.event import GroupMessageCreateEvent
    from nonebot.adapters.qq.models.qq import GroupMemberAuthor

    return GroupMessageCreateEvent(
        id="msg-1",
        content="hello",
        timestamp="2026-11-11T00:00:00+08:00",
        author=GroupMemberAuthor(
            id="member-1",
            bot=False,
            member_openid="member-1",
            member_role="member",
        ),
        group_id="group-1",
        group_openid="group-openid-1",
    )


def _snapshot(user_id="", group_id="", service=None, bot_id="10000"):
    return AuthSnapshot(
        bot_id=bot_id,
        platform="test",
        user_id=user_id,
        group_id=group_id,
        is_master=False,
        service=service,
        matcher_label=service or "probe",
    )


@pytest.fixture
def clean_status(monkeypatch):
    from ATRI.bot.status import BotStatus, GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu())
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )


@pytest.fixture
def probe_service():
    from ATRI.service import Service, ServiceTools

    name = "__auth_phase1_probe__"
    Service(name, "phase1 probe", "0", Service.ServiceType.OTHER)
    tools = ServiceTools(name)
    try:
        yield name, tools
    finally:
        tools.del_service()
        ServiceTools.service_list.pop(name, None)


# ------------------------------------------------------------ 设置


def test_settings_default_created(tmp_path):
    from ATRI.auth import settings as auth_settings

    config = auth_settings.get_settings()

    assert config.enabled is True
    assert config.trace_buffer == 500
    assert auth_settings.SETTINGS_FILE.is_file()


def test_settings_disabled_skips_pipeline(monkeypatch):
    from ATRI.auth import settings as auth_settings
    from ATRI.auth.pipeline import auth_preprocessor
    from ATRI.bot.status import GlobalStatus, Statu

    auth_settings.SETTINGS_FILE.write_text('{"enabled": false}', encoding="utf-8")
    auth_settings.reset_cache()
    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))

    result = asyncio.run(
        auth_preprocessor(FakeEvent("123", "456"), FakeBot(), FakeMatcher(), {})
    )

    assert result is None


# ------------------------------------------------------------ 全局状态


def test_global_disabled(monkeypatch):
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))

    result = policy.evaluate(_snapshot("123", "456"))

    assert result.denied
    assert result.reason is BlockReason.GLOBAL_DISABLED
    assert result.stage == "global"


def test_global_user_banned(monkeypatch):
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu(user_black_list=["123"]))

    result = policy.evaluate(_snapshot("123", "456"))

    assert result.reason is BlockReason.USER_BANNED


def test_global_group_banned(monkeypatch):
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu(group_black_list=["456"]))

    result = policy.evaluate(_snapshot("123", "456"))

    assert result.reason is BlockReason.GROUP_BANNED


def test_global_whitelist_group_not_allowed(monkeypatch):
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(
        GlobalStatus,
        "status",
        Statu(is_group_black_list=False, group_white_list=["999"]),
    )

    result = policy.evaluate(_snapshot("123", "456"))

    assert result.reason is BlockReason.GROUP_NOT_ALLOWED


# ------------------------------------------------------------ 机器人状态


def test_bot_disabled(monkeypatch):
    from ATRI.bot.status import BotStatus, Statu

    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu(enable=False))
    )

    result = policy.evaluate(_snapshot("123", "456"))

    assert result.reason is BlockReason.BOT_DISABLED
    assert result.stage == "bot"


def test_bot_master_bypasses_user_blacklist(monkeypatch):
    import ATRI.bot.status as bot_status
    from ATRI.bot.status import BotStatus, Statu

    monkeypatch.setattr(
        BotStatus,
        "get_bot_statu",
        classmethod(
            lambda cls, bot_id: Statu(user_black_list=["123"], group_black_list=["456"])
        ),
    )
    monkeypatch.setattr(bot_status, "is_master_user", lambda user_id: True)

    result = policy.evaluate(_snapshot("123", "456"))

    assert result.decision is policy.Decision.ALLOW


# ------------------------------------------------------------ 服务配置


def test_service_disabled(probe_service):
    from ATRI.service import ServiceConfig

    _, tools = probe_service
    tools.save_service_config(ServiceConfig(enabled=False))

    assert tools.check_service("123", "456") is BlockReason.SERVICE_DISABLED
    assert tools.auth_service("123", "456") is False


def test_service_user_disabled(probe_service):
    from ATRI.service import ServiceConfig

    _, tools = probe_service
    tools.save_service_config(ServiceConfig(disable_user=["123"]))

    assert tools.check_service("123", "456") is BlockReason.SERVICE_USER_DISABLED
    assert tools.check_service("124", "456") is None


def test_service_group_disabled(probe_service):
    from ATRI.service import ServiceConfig

    _, tools = probe_service
    tools.save_service_config(ServiceConfig(disable_group=["456"]))

    assert tools.check_service("123", "456") is BlockReason.SERVICE_GROUP_DISABLED
    assert tools.check_service("123", "789") is None


def test_service_group_whitelist(probe_service):
    from ATRI.service import ServiceConfig

    _, tools = probe_service
    tools.save_service_config(ServiceConfig(white_list_mode=True, white_list=["789"]))

    assert (
        tools.check_service("123", "456") is BlockReason.SERVICE_GROUP_NOT_IN_WHITELIST
    )
    assert tools.check_service("123", "789") is None


def test_policy_reaches_service_stage(probe_service, clean_status):
    from ATRI.service import ServiceConfig

    name, tools = probe_service
    tools.save_service_config(ServiceConfig(disable_user=["123"]))

    result = policy.evaluate(_snapshot("123", "456", service=name))

    assert result.denied
    assert result.reason is BlockReason.SERVICE_USER_DISABLED
    assert result.stage == "service"


def test_policy_global_before_service(probe_service, monkeypatch):
    from ATRI.bot.status import GlobalStatus, Statu
    from ATRI.service import ServiceConfig

    name, tools = probe_service
    tools.save_service_config(ServiceConfig(enabled=False))
    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))

    result = policy.evaluate(_snapshot("123", "456", service=name))

    assert result.reason is BlockReason.GLOBAL_DISABLED
    assert result.stage == "global"


# ------------------------------------------------------------ 流水线与追踪


def test_preprocessor_blocks_service_with_reason(probe_service, clean_status):
    from ATRI.auth.pipeline import auth_preprocessor
    from ATRI.service import ServiceConfig

    name, tools = probe_service
    tools.save_service_config(ServiceConfig(disable_group=["456"]))

    with pytest.raises(IgnoredException) as exc_info:
        asyncio.run(
            auth_preprocessor(
                FakeEvent("123", "456"), FakeBot(), FakeMatcher(service_name=name), {}
            )
        )

    assert "service_group_disabled" in str(exc_info.value)


def test_trace_records_deny(monkeypatch):
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))

    result = policy.evaluate(_snapshot("123", "456"))
    trace_buffer.record(
        decision=result.decision.value,
        stage=result.stage,
        reason=result.reason,
        service="probe",
        bot_id="10000",
        user_id="123",
        group_id="456",
    )

    latest = trace_buffer.recent(1)[0]
    assert latest.decision == "deny"
    assert latest.reason == "global_disabled"
    assert latest.stage == "global"


def test_trace_capacity_configure():
    trace_buffer.clear()
    trace_buffer.configure(2)
    for i in range(3):
        trace_buffer.record(
            decision="allow",
            stage="pipeline",
            reason=None,
            service="probe",
            bot_id="1",
            user_id=str(i),
            group_id="",
        )

    assert trace_buffer.capacity == 2
    assert [t.user_id for t in trace_buffer.recent()] == ["1", "2"]


# ------------------------------------------------------------ 双适配器身份提取


def test_qq_event_identity_uses_get_user_id():
    from ATRI.auth.snapshot import event_group_id, event_user_id

    event = _qq_group_event()

    assert event_user_id(event) == "member-1"
    assert event_group_id(event) == "group-1"


def test_qq_group_event_blocked_by_group_blacklist(monkeypatch):
    from ATRI.auth.pipeline import auth_preprocessor
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu(group_black_list=["group-1"]))

    with pytest.raises(IgnoredException) as exc_info:
        asyncio.run(auth_preprocessor(_qq_group_event(), FakeBot(), FakeMatcher(), {}))

    assert "group_banned" in str(exc_info.value)


def test_route_gate_skips_self_and_empty_events():
    from ATRI.auth.pipeline import route_gate

    assert route_gate(FakeEvent("456", ""), FakeBot())
    assert not route_gate(FakeEvent("10000", ""), FakeBot())
    assert not route_gate(FakeEvent("", ""), FakeBot())
