"""S8：消息级限流（user / group / global）。

服务级 ``cd/max_count`` 管的是「这个功能」；这里管「这个主体收消息的速度」。
同一条事件命中多个 matcher 时只计一次，拒绝记录进 auth trace。
"""

import pytest
from nonebot.exception import IgnoredException

from ATRI.auth import limit
from ATRI.auth import settings as auth_settings
from ATRI.auth import trace as auth_trace
from ATRI.auth.pipeline import auth_preprocessor
from ATRI.auth.policy import Decision, check_rate
from ATRI.auth.reason import BlockReason
from ATRI.auth.snapshot import AuthSnapshot
from ATRI.bot.status import BotStatus, GlobalStatus, Statu


def _snapshot(user_id="u1", group_id="g1", bot_id="10000") -> AuthSnapshot:
    return AuthSnapshot(
        bot_id=bot_id,
        platform="test",
        user_id=user_id,
        group_id=group_id,
        is_master=False,
        service=None,
        matcher_label=None,
    )


def _settings(**kwargs) -> auth_settings.AuthSettings:
    values = {
        "rate_limit_enabled": True,
        "rate_limit_scope": "user",
        "rate_limit_window": 10.0,
        "rate_limit_max": 2,
    }
    values.update(kwargs)
    return auth_settings.AuthSettings(**values)


def test_rate_settings_default_to_user_scope():
    settings = auth_settings.AuthSettings()

    assert settings.rate_limit_enabled is True
    assert settings.rate_limit_scope == "user"
    assert settings.rate_limit_window == 10.0
    assert settings.rate_limit_max == 20


def test_user_scope_blocks_third_message(monkeypatch):
    monkeypatch.setattr(limit, "now", lambda: 100.0)
    settings = _settings()

    assert check_rate(_snapshot("u1"), settings).decision is Decision.ALLOW
    assert check_rate(_snapshot("u1"), settings).decision is Decision.ALLOW
    blocked = check_rate(_snapshot("u1"), settings)

    assert blocked.denied
    assert blocked.reason is BlockReason.MESSAGE_RATE
    assert blocked.stage == "rate"
    # 另一个用户不受影响
    assert check_rate(_snapshot("u2"), settings).decision is Decision.ALLOW


def test_rate_window_slides_forward(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(limit, "now", lambda: clock[0])
    settings = _settings(rate_limit_window=10.0, rate_limit_max=1)

    assert check_rate(_snapshot("u1"), settings).decision is Decision.ALLOW
    assert check_rate(_snapshot("u1"), settings).denied

    clock[0] = 111.0
    assert check_rate(_snapshot("u1"), settings).decision is Decision.ALLOW


def test_group_scope_shares_limit_between_users(monkeypatch):
    monkeypatch.setattr(limit, "now", lambda: 100.0)
    settings = _settings(rate_limit_scope="group", rate_limit_max=1)

    assert check_rate(_snapshot("u1", "g1"), settings).decision is Decision.ALLOW
    assert check_rate(_snapshot("u2", "g1"), settings).denied
    assert check_rate(_snapshot("u2", "g2"), settings).decision is Decision.ALLOW


def test_global_scope_shares_limit_everywhere(monkeypatch):
    monkeypatch.setattr(limit, "now", lambda: 100.0)
    settings = _settings(rate_limit_scope="global", rate_limit_max=1)

    assert check_rate(_snapshot("u1", "g1"), settings).decision is Decision.ALLOW
    assert check_rate(_snapshot("u2", "g2"), settings).denied


def test_disabled_rate_limit_allows_everything(monkeypatch):
    monkeypatch.setattr(limit, "now", lambda: 100.0)
    settings = _settings(rate_limit_enabled=False, rate_limit_max=1)

    for _ in range(10):
        assert check_rate(_snapshot("u1"), settings).decision is Decision.ALLOW


class FakeBot:
    self_id = "10000"

    async def send(self, event, message, **kwargs):
        return {"message_id": 1}


class FakeMatcher:
    def __init__(self, service_name=None):
        self.service_name = service_name
        self.module_name = service_name or "probe_module"
        self.state = {}


class FakeEvent:
    def __init__(self, user_id="u1", group_id="g1"):
        self.user_id = user_id
        self.group_id = group_id


@pytest.fixture(autouse=True)
def allow_status(monkeypatch):
    monkeypatch.setattr(GlobalStatus, "status", Statu())
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )


async def test_pipeline_counts_once_per_event_and_traces_deny(monkeypatch):
    monkeypatch.setattr(limit, "now", lambda: 100.0)
    auth_settings.save_settings(_settings(rate_limit_max=1))
    auth_trace.trace_buffer.clear()
    event = FakeEvent()
    bot = FakeBot()

    state = {}
    # 同一条事件的两个 matcher 共用 state：第二次不再计数。
    await auth_preprocessor(event, bot, FakeMatcher(), state)
    await auth_preprocessor(event, bot, FakeMatcher(), state)

    # 新事件（新 state）同样用户在窗口内被拒。
    with pytest.raises(IgnoredException, match="message_rate"):
        await auth_preprocessor(event, bot, FakeMatcher(), {})

    denied = [
        record
        for record in auth_trace.trace_buffer.recent()
        if record.reason == BlockReason.MESSAGE_RATE.value
    ]
    assert denied
    assert denied[-1].stage == "rate"
