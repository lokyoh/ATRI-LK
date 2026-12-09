"""内心状态必须只有一个来源。

真实数据里判断链路读到的是上一次对话留下的旧值：日志里 10:52 注入的状态是
「空闲」，11:53 的判断理由却写「她正在睡觉」。两处读过同一份状态副本，
但只有思考链路会按作息重算 fatigue、跟随日程更新 attention。
"""

import pytest


def _state_mod():
    from ATRI.system.agent.agent import state

    return state


@pytest.fixture
def store(monkeypatch):
    """把状态存储换成内存对象：不读也不写开发机的真库。"""
    mod = _state_mod()
    saved = []
    current = mod.InnerState()

    monkeypatch.setattr(mod.state_store, "load", lambda: current)
    monkeypatch.setattr(mod.state_store, "save", lambda s: saved.append(s.to_dict()))
    return current, saved


def test_sync_state_recomputes_fatigue_by_hour(store, monkeypatch):
    """13 点的疲劳是作息决定的，不该等于上一次对话留下的值。"""
    mod = _state_mod()
    current, saved = store
    current.fatigue = 0.1  # 早上留下的旧值
    monkeypatch.setattr(mod, "current_activity", lambda now_ts=None: "")

    result = mod.sync_state(1794630000.0)  # 2026-11-14 13:xx 本地时间

    assert result.fatigue == mod.fatigue_for_hour(13)
    assert current.fatigue == mod.fatigue_for_hour(13)


def test_sync_state_follows_schedule_activity(store, monkeypatch):
    mod = _state_mod()
    monkeypatch.setattr(mod, "current_activity", lambda now_ts=None: "午饭")

    result = mod.sync_state(1794630000.0)

    assert result.attention == "午饭"


def test_sync_state_ignores_sleep_placeholder(store, monkeypatch):
    """睡眠占位不算「正在做什么」——否则她会在凌晨说自己「正在睡觉」。"""
    mod = _state_mod()
    current, _ = store
    current.attention = "看书"
    monkeypatch.setattr(mod, "current_activity", lambda now_ts=None: "睡眠中。")

    result = mod.sync_state(1794600000.0)

    assert result.attention == "看书"


def test_sync_state_skips_write_when_nothing_changed(store, monkeypatch):
    """判断链路每条消息都调一次，没变化就不该写库。"""
    mod = _state_mod()
    current, saved = store
    ts = 1794630000.0
    monkeypatch.setattr(mod, "current_activity", lambda now_ts=None: "午饭")
    current.fatigue = mod.fatigue_for_hour(13)
    current.attention = "午饭"
    current.updated_at = ts

    mod.sync_state(ts)

    assert saved == []


def test_state_prompt_never_raises(store, monkeypatch):
    """读状态失败只应降级成空串，不能把调用方拖挂。"""
    mod = _state_mod()
    monkeypatch.setattr(
        mod,
        "sync_state",
        lambda now_ts=None: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    assert mod.state_prompt() == ""
