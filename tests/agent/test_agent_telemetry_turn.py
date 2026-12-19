"""回合埋点必须落盘（R5）。

真实数据里 ``turn`` / ``feel`` 30 天一条没有，而同文件里的 ``tool`` /
``outbox`` 正常——采集器没坏，是收尾前任何一步异常都会跳过埋点。
这里直接调收尾函数，钉住「drain 被取消 / 结算抛 BaseException 也照样写 turn」。
"""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from ATRI.system.agent.agent import telemetry as telemetry_module
from ATRI.system.agent.brain import thinking as thinking_module


class _Outbox:
    def __init__(self, exc=None):
        self.exc = exc

    async def drain(self, timeout=30.0):
        if self.exc is not None:
            raise self.exc


class _Sender:
    sent_count = 0


def _events(tmp_path):
    rows = []
    for path in tmp_path.glob("*.jsonl"):
        rows.extend(
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    return rows


async def _finish(tmp_path, monkeypatch, outbox, settle=None):
    monkeypatch.setattr(telemetry_module, "_telemetry_dir", lambda: tmp_path)
    telemetry_module.telemetry.configure(True, False)
    monkeypatch.setattr(
        thinking_module,
        "settle_from_turn",
        settle
        if settle is not None
        else (lambda **kwargs: SimpleNamespace(mood=0.1, irritation=0.2)),
    )
    monkeypatch.setattr(thinking_module, "_burst_count", lambda history, uid: 1)
    monkeypatch.setattr(thinking_module, "get_user_group", lambda uid: "主人")
    monkeypatch.setattr(thinking_module, "bump_familiarity", lambda uid: None)

    await thinking_module._finish_turn(
        chat_id="10001",
        user_id="20002",
        sender=_Sender(),
        outbox=outbox,
        history_list=[],
        rounds=2,
        started=time.perf_counter(),
        limit=5,
        failed=False,
        mode="chat",
    )


async def test_turn_and_feel_are_written(tmp_path, monkeypatch):
    await _finish(tmp_path, monkeypatch, _Outbox())

    events = _events(tmp_path)
    turns = [row for row in events if row["event"] == "turn"]
    feels = [row for row in events if row["event"] == "feel"]

    assert len(turns) == 1
    turn = turns[0]
    assert turn["chat_id"] == "10001"
    assert turn["rounds"] == 2
    assert isinstance(turn["duration"], float)
    assert turn["hit_limit"] is False
    assert turn["failed"] is False
    assert turn["proactive"] is False
    assert turn["mode"] == "chat"
    assert feels and feels[0]["source"] == "turn_settle"


async def test_turn_is_written_when_drain_is_cancelled(tmp_path, monkeypatch):
    with pytest.raises(asyncio.CancelledError):
        await _finish(tmp_path, monkeypatch, _Outbox(asyncio.CancelledError()))

    turns = [row for row in _events(tmp_path) if row["event"] == "turn"]
    assert len(turns) == 1
    assert turns[0]["rounds"] == 2


async def test_turn_is_written_when_settlement_raises(tmp_path, monkeypatch):
    def boom(**kwargs):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        await _finish(tmp_path, monkeypatch, _Outbox(), settle=boom)

    assert [row for row in _events(tmp_path) if row["event"] == "turn"]


async def test_proactive_flag_follows_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(
        thinking_module,
        "settle_from_turn",
        lambda **kwargs: SimpleNamespace(mood=0.0, irritation=0.0),
    )
    monkeypatch.setattr(telemetry_module, "_telemetry_dir", lambda: tmp_path)
    telemetry_module.telemetry.configure(True, False)

    await thinking_module._finish_turn(
        chat_id="1",
        user_id="2",
        sender=_Sender(),
        outbox=_Outbox(),
        history_list=[],
        rounds=6,
        started=time.perf_counter(),
        limit=5,
        failed=True,
        mode="initiative",
    )

    turn = next(row for row in _events(tmp_path) if row["event"] == "turn")
    assert turn["proactive"] is True
    assert turn["hit_limit"] is True
    assert turn["failed"] is True
