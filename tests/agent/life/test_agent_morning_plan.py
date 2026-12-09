"""早间生活计划：挂在「主动开口」的按群配置里。"""

import asyncio
import datetime

import pytest

from ATRI.utils.datetime import TIMEZONE


@pytest.fixture()
def cfg(monkeypatch):
    import importlib

    config_singleton = importlib.import_module("ATRI.system.agent.config").config
    store: dict = {"proactive_start_enabled": True, "proactive_start": {}}
    monkeypatch.setattr(config_singleton, "get", lambda key, *a, **k: store.get(key))
    return store


_ALWAYS_OPEN = {"hour_start": 0, "hour_end": 24}


def _bot():
    return type("B", (), {"self_id": "123"})()


def _patch(monkeypatch, mod, groups, hour=6):
    monkeypatch.setattr(mod, "_available_bots", lambda: [_bot()])
    monkeypatch.setattr(mod, "proactive_groups", lambda bot_id: groups)
    monkeypatch.setattr(mod, "has_dialog_model", lambda: True)
    monkeypatch.setattr(
        "ATRI.utils.datetime.now",
        lambda *a, **k: datetime.datetime(2026, 1, 1, hour, tzinfo=TIMEZONE),
    )


def test_master_switch_off_skips(cfg, monkeypatch):
    from ATRI.system.agent.agent import initiative_start as mod

    cfg["proactive_start_enabled"] = False
    assert asyncio.run(mod.morning_life_plan()) is False


def test_no_dialog_model_skips(cfg, monkeypatch):
    from ATRI.system.agent.agent import initiative_start as mod

    monkeypatch.setattr(mod, "has_dialog_model", lambda: False)
    assert asyncio.run(mod.morning_life_plan()) is False


def test_group_without_morning_plan_is_skipped(cfg, monkeypatch):
    from ATRI.system.agent.agent import initiative_start as mod

    calls = []

    async def fake(chat_id, bot, cue, sender, *, mode):
        calls.append(chat_id)

    _patch(monkeypatch, mod, ["456"])
    monkeypatch.setattr(mod, "run_agent_once", fake)
    monkeypatch.setattr(mod, "group_settings", lambda b, c: dict(_ALWAYS_OPEN))

    assert asyncio.run(mod.morning_life_plan()) is False
    assert calls == []


def test_only_runs_on_its_own_hour(cfg, monkeypatch):
    from ATRI.system.agent.agent import initiative_start as mod

    calls = []

    async def fake(chat_id, bot, cue, sender, *, mode):
        calls.append(chat_id)
        sender.sent = ["早安"]
        sender.sent_count = 1

    _patch(monkeypatch, mod, ["456"], hour=6)
    monkeypatch.setattr(mod, "run_agent_once", fake)
    monkeypatch.setattr(
        mod, "group_settings", lambda b, c: {**_ALWAYS_OPEN, "morning_plan": True}
    )

    assert asyncio.run(mod.morning_life_plan()) is True
    assert calls == ["456"]


def test_other_hour_does_nothing(cfg, monkeypatch):
    from ATRI.system.agent.agent import initiative_start as mod

    calls = []

    async def fake(chat_id, bot, cue, sender, *, mode):
        calls.append(chat_id)

    _patch(monkeypatch, mod, ["456"], hour=9)
    monkeypatch.setattr(mod, "run_agent_once", fake)
    monkeypatch.setattr(
        mod,
        "group_settings",
        lambda b, c: {**_ALWAYS_OPEN, "morning_plan": True, "morning_hour": 6},
    )

    assert asyncio.run(mod.morning_life_plan()) is False
    assert calls == []


def test_speak_window_still_applies(cfg, monkeypatch):
    from ATRI.system.agent.agent import initiative_start as mod

    calls = []

    async def fake(chat_id, bot, cue, sender, *, mode):
        calls.append(chat_id)

    _patch(monkeypatch, mod, ["456"], hour=6)
    monkeypatch.setattr(mod, "run_agent_once", fake)
    monkeypatch.setattr(
        mod,
        "group_settings",
        lambda b, c: {"hour_start": 9, "hour_end": 22, "morning_plan": True},
    )

    assert asyncio.run(mod.morning_life_plan()) is False
    assert calls == []
