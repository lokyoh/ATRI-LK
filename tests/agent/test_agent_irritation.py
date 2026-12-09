"""烦躁度要有真实输入。

真实数据里 21 条 feel 全是 ``turn_settle``、irritation 每一条都是 0.0，
于是 initiative.py 与 initiative_start.py 里的两个 irritation 闸门是死代码。
现在由既有事实推导：同一个人连发、在她该睡觉/很累的时候被叫到。
"""

import pytest


def _state_mod():
    from ATRI.system.agent.agent import state

    return state


@pytest.fixture
def store(monkeypatch):
    mod = _state_mod()
    current = mod.InnerState()
    monkeypatch.setattr(mod.state_store, "load", lambda: current)
    monkeypatch.setattr(mod.state_store, "save", lambda s: None)
    return current


def test_single_message_does_not_raise_irritation(store):
    """偶尔一句不该让她不耐烦。"""
    mod = _state_mod()

    result = mod.settle_from_turn(replied=True, rounds=1, burst=1)

    assert result.irritation == 0.0


def test_burst_raises_irritation_toward_target(store):
    """被同一个人连追三条，烦躁开始累积。"""
    mod = _state_mod()

    result = mod.settle_from_turn(replied=True, rounds=1, burst=mod.BURST_MESSAGES)

    assert result.irritation > 0.0
    assert result.irritation < mod.BURST_IRRITATION  # 一次只拉 25%，不会突变


def test_repeated_bursts_reach_gate(store):
    """累积到 0.25 以上，``describe`` 才会出现「你有点不耐烦」。"""
    mod = _state_mod()

    result = None
    for _ in range(6):
        result = mod.settle_from_turn(replied=True, rounds=1, burst=mod.BURST_MESSAGES)

    assert result.irritation >= 0.25
    assert "不耐烦" in result.describe() or "不高兴" in result.describe()


def test_tired_hour_adds_irritation(store):
    """在自己该睡觉的时段被叫到，也算一种打扰。"""
    mod = _state_mod()
    store.fatigue = 0.9

    result = mod.settle_from_turn(replied=True, rounds=1, burst=0)

    assert result.irritation > 0.0


def test_irritation_decays_between_quiet_turns(store):
    """安静下来之后该回归基线——记仇不能记一整天。"""
    mod = _state_mod()
    store.irritation = 0.5
    store.updated_at = 1794600000.0

    result = mod.settle_from_turn(replied=False, rounds=0, now_ts=1794600000.0 + 3600)

    assert result.irritation < 0.5
