"""S9：引用消息解析与引用回复发送。

引用段通常只有 id，原文要额外调 ``get_msg``：解析必须是延迟的、有超时、
有深度上限，任何失败都退化为 ``[引用了某条消息]``。发送侧默认不发引用，
开启后只给本轮第一条输出挂一次（仅 OneBot）。
"""

import asyncio

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from ATRI.adapter.channel import SENT
from ATRI.system.agent.agent import history as history_mod
from ATRI.system.agent.agent.function_calling import FunctionCallingData
from ATRI.system.agent.agent.history import REPLY_FALLBACK, LLMMessage
from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob
from ATRI.system.agent.agent.reply_pipeline import reset_recent


class FakeBot:
    def __init__(self, reply=None, error=None, delay=0.0):
        self.self_id = "10000"
        self.reply = reply
        self.error = error
        self.delay = delay
        self.calls = []

    async def get_msg(self, message_id):
        self.calls.append(message_id)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.reply


def _reply_segment(message_id: int | str) -> MessageSegment:
    return MessageSegment("reply", {"id": str(message_id)})


def _run(coro):
    return asyncio.run(coro)


def test_reply_id_is_fetched_lazily():
    bot = FakeBot(
        reply={
            "sender": {"user_id": 123, "nickname": "布丁"},
            "message": [{"type": "text", "data": {"text": "原始消息"}}],
        }
    )
    message = Message([_reply_segment(4412), MessageSegment.text("收到")])

    msg = _run(LLMMessage.create("10000", message, None, "g1"))

    # 创建阶段不拉取
    assert bot.calls == []
    text = _run(msg.get_message(bot))
    assert bot.calls == [4412]
    assert text == "[回复 布丁 id:123 [原始消息]]收到"

    # 同一条消息重复渲染不重复请求
    _run(msg.get_message(bot))
    assert bot.calls == [4412]


def test_inline_reply_skips_fetch():
    bot = FakeBot(error=RuntimeError("不应调用"))
    reply = {
        "id": "77",
        "sender": {"user_id": 9, "nickname": "阿草"},
        "message": [{"type": "text", "data": {"text": "内联原文"}}],
    }
    message = Message([MessageSegment("reply", reply)])

    msg = _run(LLMMessage.create("10000", message, None, "g1"))
    text = _run(msg.get_message(bot))

    assert bot.calls == []
    assert text == "[回复 阿草 id:9 [内联原文]]"


def test_fetch_failure_degrades_to_placeholder():
    bot = FakeBot(error=RuntimeError("平台不可用"))
    message = Message([_reply_segment(1), MessageSegment.text("正文")])

    msg = _run(LLMMessage.create("10000", message, None, "g1"))

    assert _run(msg.get_message(bot)) == f"{REPLY_FALLBACK}正文"
    # 同步文本同样不抛
    assert f"{REPLY_FALLBACK}正文" == msg.get_message_str()


def test_fetch_timeout_degrades_to_placeholder(monkeypatch):
    monkeypatch.setattr(history_mod, "REPLY_FETCH_TIMEOUT", 0.01)
    bot = FakeBot(
        reply={"sender": {"user_id": 1, "nickname": "慢"}, "message": []},
        delay=1.0,
    )
    message = Message([_reply_segment(1)])

    msg = _run(LLMMessage.create("10000", message, None, "g1"))

    assert _run(msg.get_message(bot)) == REPLY_FALLBACK


def test_reply_depth_is_capped(monkeypatch):
    """两层引用后不再向上拉取，避免一条引用链无限递归。"""
    counter = {"n": 0}

    class ChainBot(FakeBot):
        async def get_msg(self, message_id):
            counter["n"] += 1
            if counter["n"] > history_mod.REPLY_MAX_DEPTH:
                raise AssertionError("超过深度上限仍在拉取")
            return {
                "sender": {"user_id": message_id, "nickname": f"u{message_id}"},
                "message": [_reply_segment(int(message_id) + 1)],
            }

    message = Message([_reply_segment(1)])

    msg = _run(LLMMessage.create("10000", message, None, "g1"))
    text = _run(msg.get_message(ChainBot()))

    assert counter["n"] == history_mod.REPLY_MAX_DEPTH
    assert REPLY_FALLBACK in text


class FakeHistory:
    def __init__(self):
        self.responses = []

    def add_response(self, text):
        self.responses.append(text)


class FakeSender:
    mtype = 0

    def __init__(self):
        self.payloads = []
        self.sent_count = 0

    async def send(self, message):
        self.payloads.append(message)
        self.sent_count += 1
        return SENT


def _data(reply_id="4412", mtype=0):
    sender = FakeSender()
    sender.mtype = mtype
    return FunctionCallingData(
        "2000000001",
        "100000001",
        sender,
        {},
        FakeHistory(),
        reply_to_message_id=reply_id,
    )


def _send(job):
    async def main():
        outbox = ChatOutbox(inter_message_delay=0)
        return await outbox._send_text(job, ["第一句", "第二句"])

    return _run(main())


@pytest.fixture(autouse=True)
def _clean_recent():
    reset_recent()
    yield
    reset_recent()


def test_quote_disabled_sends_plain_text(monkeypatch):
    monkeypatch.setattr(
        ChatOutbox,
        "_config_value",
        staticmethod(
            lambda key, default: False if key == "quote_on_reply" else default
        ),
    )
    data = _data()
    job = ReplyJob(kind="text", intent="第一句", name="say", data=data)

    _send(job)

    assert data.sender.payloads == ["第一句", "第二句"]


def test_quote_only_first_message(monkeypatch):
    monkeypatch.setattr(
        ChatOutbox,
        "_config_value",
        staticmethod(lambda key, default: True if key == "quote_on_reply" else default),
    )
    data = _data()
    job = ReplyJob(kind="text", intent="第一句", name="say", data=data)

    _send(job)

    first, second = data.sender.payloads
    assert isinstance(first, Message)
    assert first[0].type == "reply"
    assert first[0].data["id"] == "4412"
    assert first[1].data["text"] == "第一句"
    assert second == "第二句"


def test_quote_skipped_on_qq_channel(monkeypatch):
    monkeypatch.setattr(
        ChatOutbox,
        "_config_value",
        staticmethod(lambda key, default: True if key == "quote_on_reply" else default),
    )
    data = _data(mtype=1)
    job = ReplyJob(kind="text", intent="第一句", name="say", data=data)

    _send(job)

    assert data.sender.payloads[0] == "第一句"


def test_quote_skipped_without_incoming_message_id(monkeypatch):
    monkeypatch.setattr(
        ChatOutbox,
        "_config_value",
        staticmethod(lambda key, default: True if key == "quote_on_reply" else default),
    )
    data = _data(reply_id="")
    job = ReplyJob(kind="text", intent="第一句", name="say", data=data)

    _send(job)

    assert data.sender.payloads[0] == "第一句"
