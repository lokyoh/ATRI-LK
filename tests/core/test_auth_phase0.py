"""阶段 0：鉴权流水线骨架与双适配器事件验证。

验收点：

1. ``ATRI.auth.pipeline`` 已导入，``auth_preprocessor`` 注册进 NoneBot 的
   run preprocessor 集合（而不是只存在于模块里），且能接收 ``matcher``。
2. OneBot v11 与 QQ 官方的群消息事件都能被 preprocessor 处理，不因字段
   差异（``user_id`` / ``group_id`` / ``group_openid``）报错。
3. 拦截时抛出 ``IgnoredException``，消息里带稳定的 reason code。
4. ``Service`` 创建的 matcher 同时暴露 ``service_name`` 与 ``module_name``，
   且都等于服务名。
"""

import asyncio
import inspect

import pytest
from nonebot.exception import IgnoredException
from nonebot.message import _run_preprocessors


class FakeBot:
    """preprocessor 只读取 ``self_id``，不需要完整 Bot。"""

    self_id = "10000"


class FakeMatcher:
    """直接调用 preprocessor 时替代 NoneBot 注入的 matcher。"""

    service_name = "probe"
    module_name = "probe"


def _onebot_group_event():
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
    from nonebot.adapters.onebot.v11.event import Sender

    return GroupMessageEvent(
        time=0,
        self_id=10000,
        post_type="message",
        sub_type="normal",
        user_id=123456,
        message_type="group",
        message_id=1,
        message=Message("hello"),
        original_message=Message("hello"),
        raw_message="hello",
        font=0,
        sender=Sender(user_id=123456),
        to_me=False,
        group_id=654321,
    )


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


@pytest.fixture
def clean_status(monkeypatch):
    """隔离本机真实黑名单，保证“放行”用例稳定。"""
    from ATRI.bot.status import BotStatus, GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu())
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )


def test_pipeline_registered():
    """preprocessor 必须真的注册到 NoneBot，而不是只被定义。"""
    from ATRI.auth import pipeline

    calls = {getattr(dep.call, "__name__", None) for dep in _run_preprocessors}

    assert pipeline.auth_preprocessor.__name__ in calls
    assert "matcher" in inspect.signature(pipeline.auth_preprocessor).parameters


def test_onebot_group_event_passes(clean_status):
    from ATRI.auth.pipeline import auth_preprocessor

    result = asyncio.run(
        auth_preprocessor(_onebot_group_event(), FakeBot(), FakeMatcher(), {})
    )

    assert result is None


def test_qq_group_event_passes(clean_status):
    from ATRI.auth.pipeline import auth_preprocessor

    result = asyncio.run(
        auth_preprocessor(_qq_group_event(), FakeBot(), FakeMatcher(), {})
    )

    assert result is None


def test_trace_records_duration(clean_status):
    from ATRI.auth import trace as auth_trace
    from ATRI.auth.pipeline import auth_preprocessor

    auth_trace.trace_buffer.clear()
    asyncio.run(auth_preprocessor(_onebot_group_event(), FakeBot(), FakeMatcher(), {}))

    entry = auth_trace.trace_buffer.recent(1)[0]
    assert entry.duration_ms >= 0.0
    assert "duration=" in entry.as_log()

    trace = auth_trace.trace_buffer.record(
        decision="allow",
        stage="global",
        reason=None,
        service=None,
        bot_id="1",
        user_id="2",
        group_id="3",
        duration_ms=12.3456,
    )
    assert trace.duration_ms == 12.346
    assert auth_trace.trace_buffer.recent(1)[0].duration_ms == 12.346


def test_blocked_reason_is_reported(monkeypatch):
    from ATRI.auth.pipeline import auth_preprocessor
    from ATRI.bot.status import GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))

    with pytest.raises(IgnoredException) as exc_info:
        asyncio.run(
            auth_preprocessor(_onebot_group_event(), FakeBot(), FakeMatcher(), {})
        )

    assert "global_disabled" in str(exc_info.value)


def test_service_matcher_exposes_service_name():
    from ATRI.dir import CONFIG_DIR
    from ATRI.service import Service, ServiceTools

    name = "__auth_phase0_probe__"
    service = Service(name, "phase0 probe", "0", Service.ServiceType.OTHER)
    try:
        matcher = service.on_message("probe", "probe")

        assert matcher.service_name == name
        assert matcher.module_name == name
    finally:
        asyncio.run(service.unload())
        ServiceTools.service_list.pop(name, None)
        (CONFIG_DIR / f"{name}.json").unlink(missing_ok=True)
