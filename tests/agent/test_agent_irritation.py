"""烦躁度要有真实输入。

真实数据里 21 条 feel 全是 ``turn_settle``、irritation 每一条都是 0.0，
于是 initiative.py 与 initiative_start.py 里的两个 irritation 闸门是死代码。
现在由既有事实推导：同一个人连发、在她该睡觉/很累的时候被叫到。
"""

import asyncio
from types import SimpleNamespace

import pytest


def test_burst_includes_current_message(monkeypatch):
    """连发计数要算上正在触发本轮的那一条（真实历史队列 +1）。"""
    from ATRI.system.agent.brain import thinking as thinking_module

    captured = {}

    def fake_settle(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(mood=0.0, irritation=0.0)

    class _Outbox:
        async def drain(self, timeout=30.0):
            return None

    monkeypatch.setattr(thinking_module, "settle_from_turn", fake_settle)
    monkeypatch.setattr(thinking_module, "get_user_group", lambda uid: "")
    monkeypatch.setattr(thinking_module, "bump_familiarity", lambda uid: None)

    asyncio.run(
        thinking_module._finish_turn(
            chat_id="c",
            user_id="u",
            sender=SimpleNamespace(sent_count=0),
            outbox=_Outbox(),
            # chat_chain 传进来的历史不含当前消息，队列里已有 2 条，当前是第 3 条
            history_list=[SimpleNamespace(sender="u"), SimpleNamespace(sender="u")],
            current_history=SimpleNamespace(sender="u"),
            rounds=1,
            started=0.0,
            limit=5,
            failed=False,
            mode="chat",
        )
    )

    assert captured["burst"] == 3


def test_burst_includes_current_message_in_place():
    """边界：当前消息与历史拼起来正好 3 条时达到 BURST_MESSAGES。"""
    from ATRI.system.agent.agent import state
    from ATRI.system.agent.brain.thinking import _burst_count

    history = [SimpleNamespace(sender="u"), SimpleNamespace(sender="u")]
    current = SimpleNamespace(sender="u")
    assert _burst_count([*history, current], "u") == state.BURST_MESSAGES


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
