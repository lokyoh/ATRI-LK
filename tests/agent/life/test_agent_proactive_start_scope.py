"""主动开口按「机器人 → 群号」两级配置。"""

import datetime

import pytest

from ATRI.utils.datetime import TIMEZONE


@pytest.fixture()
def cfg(monkeypatch):
    """接管全局配置读取：helper 都在函数内 import 单例，只能替换它的 get。"""
    import importlib

    config_singleton = importlib.import_module("ATRI.system.agent.config").config
    store: dict = {"proactive_start_enabled": False, "proactive_start": {}}
    monkeypatch.setattr(config_singleton, "get", lambda key, *a, **k: store.get(key))
    return store


def test_master_switch_gates_everything(cfg):
    from ATRI.system.agent.agent import initiative_start as mod

    cfg["proactive_start_enabled"] = False
    ok, reason = mod.should_speak_now("456", bot_id="123")
    assert ok is False
    assert "proactive_start_enabled" in reason


def test_group_must_be_enabled(cfg):
    from ATRI.system.agent.agent import initiative_start as mod

    cfg["proactive_start_enabled"] = True
    assert mod.group_settings("123", "456") is None
    ok, reason = mod.should_speak_now("456", bot_id="123")
    assert ok is False
    assert "没有启用" in reason


def test_other_bot_is_isolated(cfg):
    from ATRI.system.agent.agent import initiative_start as mod

    cfg["proactive_start"] = {"123": {"chats": {"456": {"enabled": True}}}}
    assert mod.group_settings("123", "456") is not None
    assert mod.group_settings("999", "456") is None


def test_disabled_group_is_not_listed(cfg):
    from ATRI.system.agent.agent import initiative_start as mod

    cfg["proactive_start"] = {
        "123": {
            "chats": {
                "456": {"enabled": True},
                "789": {"enabled": False},
            }
        }
    }
    assert mod.proactive_groups("123") == ["456"]


def test_per_group_interval_and_hours():
    from ATRI.system.agent.agent import initiative_start as mod

    item = {"interval": 45, "hour_start": 9, "hour_end": 22}
    assert mod._min_interval(item) == 45 * 60
    assert mod._speak_hours(item) == (9, 22)
    assert mod._min_interval({}) == mod.MIN_INTERVAL
    assert mod._speak_hours({}) == (mod.SPEAK_HOUR_START, mod.SPEAK_HOUR_END)


def test_invalid_values_fall_back():
    from ATRI.system.agent.agent import initiative_start as mod

    assert mod._min_interval({"interval": "abc"}) == mod.MIN_INTERVAL
    assert mod._speak_hours({"hour_start": "x", "hour_end": None}) == (
        mod.SPEAK_HOUR_START,
        mod.SPEAK_HOUR_END,
    )


def test_sleep_window_is_hardcoded():
    """02:00–06:00 不看配置，任何群都不该在睡眠时段开口。"""
    from ATRI.system.agent.agent import initiative_start as mod

    ts = datetime.datetime(2026, 1, 1, 3, tzinfo=TIMEZONE).timestamp()
    ok, reason = mod.in_speak_window(ts, {"hour_start": 0, "hour_end": 24})
    assert ok is False
    assert "睡觉" in reason
