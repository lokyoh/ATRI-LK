"""投递确认（R2）：只有平台确认成功才算「她说了」。

以前 outbox 无条件把消息写进 ``_sent`` 与聊天历史、埋点也记 ``ok=true``；
平台拒绝或超时时，模型以为已经说过，下一轮继续重复同一件事，而群里一条
都没收到。这里区分三种结果：已发送 / 未发送 / 未知。
"""

import asyncio

import pytest

from ATRI.adapter.channel import SendOutcome, not_sent, unknown
from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob
from ATRI.system.agent.agent.reply_pipeline import reset_recent


@pytest.fixture(autouse=True)
def _clean_recent():
    reset_recent()
    yield
    reset_recent()


class FakeHistory:
    def __init__(self):
        self.responses = []

    def add_response(self, text):
        self.responses.append(text)


class Sender:
    def __init__(self, result=None):
        self.payloads = []
        self.sent_count = 0
        self.md_refs = []
        self.result = result

    async def send(self, message):
        self.payloads.append(message)
        if self.result is None:
            self.sent_count += 1
            return None
        return self.result


def _job(result=None, text="你好"):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        register_function_calling,
    )

    register_function_calling()
    sender = Sender(result)
    data = FunctionCallingData(
        "2000000001",
        "100000001",
        sender,
        {},
        FakeHistory(),
    )
    return ReplyJob(kind="text", intent=text, name="say", data=data), data


def _drain(job):
    async def main():
        outbox = ChatOutbox(inter_message_delay=0)
        await outbox.submit(job)
        await outbox.drain()
        return outbox

    return asyncio.run(main())


def test_sent_is_recorded_once():
    job, data = _job()

    outbox = _drain(job)

    assert data.sender.payloads == ["你好"]
    assert data.current_history.responses == ["你好"]
    assert outbox.sent == ["你好"]
    assert outbox.poll_feedback() == ["你刚才对群里说：「你好」"]


def test_failed_send_is_not_written_to_history_or_sent():
    job, data = _job(not_sent("平台拒绝"))

    outbox = _drain(job)

    assert data.sender.payloads == ["你好"]
    assert data.current_history.responses == []
    assert outbox.sent == []
    assert "上一条消息没有发出去" in outbox.poll_feedback()


def test_failed_send_stops_following_messages():
    job, data = _job(not_sent("平台拒绝"))

    async def main():
        outbox = ChatOutbox(inter_message_delay=0)
        return await outbox._send_text(job, ["第一句", "第二句"])

    result = asyncio.run(main())

    assert result.outcome is SendOutcome.NOT_SENT
    assert data.sender.payloads == ["第一句"]


def test_unknown_send_is_not_written_but_does_not_claim_failure():
    job, data = _job(unknown("超时"))

    outbox = _drain(job)

    assert data.current_history.responses == []
    assert outbox.sent == []
    feedback = outbox.poll_feedback()
    assert "上一条消息可能没有发出，状态未知" in feedback
    assert "上一条消息没有发出去" not in feedback


def test_failed_send_reports_tool_failure(monkeypatch):
    from ATRI.system.agent.agent import outbox as outbox_mod

    events = []
    monkeypatch.setattr(
        outbox_mod.telemetry,
        "record",
        lambda event, **fields: events.append((event, fields)),
    )
    job, _ = _job(not_sent("平台拒绝"))

    _drain(job)

    assert any(
        event == "tool" and fields.get("ok") is False and fields.get("name") == "say"
        for event, fields in events
    )
    assert any(
        event == "outbox" and fields.get("action") == "failed"
        for event, fields in events
    )


def test_unknown_send_reports_unknown(monkeypatch):
    from ATRI.system.agent.agent import outbox as outbox_mod

    events = []
    monkeypatch.setattr(
        outbox_mod.telemetry,
        "record",
        lambda event, **fields: events.append((event, fields)),
    )
    job, _ = _job(unknown("超时"))

    _drain(job)

    assert any(
        event == "outbox" and fields.get("action") == "unknown"
        for event, fields in events
    )
