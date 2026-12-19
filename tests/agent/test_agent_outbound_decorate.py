"""出站装饰钩子（S2）。

顺序固定在 ``outbox._decorate_text``：内容检查 → @ → 前缀 → 插件装饰器。
每一步都可跳过；命中内容检查会整条替换成兜底文案，并往当前 trace 记一条
``outbound`` 事件。
"""

import asyncio

import pytest

from ATRI.adapter.channel import SENT
from ATRI.system.agent.agent.outbox import (
    ChatOutbox,
    ReplyJob,
    clear_outbound_decorators,
    register_outbound_decorator,
)
from ATRI.system.agent.agent.reply_pipeline import reset_recent

_KEYS = (
    "outbound_banned_words",
    "outbound_fallback_text",
    "outbound_prefix",
)


@pytest.fixture(autouse=True)
def _clean_state():
    from ATRI.system.agent.config import config

    previous = {key: config.get(key) for key in _KEYS}
    reset_recent()
    clear_outbound_decorators()
    yield
    for key, value in previous.items():
        config.set(key, value)
    clear_outbound_decorators()
    reset_recent()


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
        self.md_refs = []

    async def send(self, message):
        self.payloads.append(message)
        self.sent_count += 1
        return SENT


def _data(sender):
    from ATRI.system.agent.agent.function_calling import FunctionCallingData

    return FunctionCallingData(
        "2000000001",
        "100000001",
        sender,
        {},
        FakeHistory(),
    )


def _run(job, recorder=None):
    from ATRI import trace

    async def main():
        outbox = ChatOutbox(inter_message_delay=0)
        await outbox.submit(job)
        await outbox.drain()
        return outbox

    if recorder is not None:
        with trace.use(recorder):
            asyncio.run(main())
    else:
        asyncio.run(main())
    return job.data


def _job(text, *, data=None, kind="text", name="say"):
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()
    sender = FakeSender()
    data = data or _data(sender)
    return (
        ReplyJob(kind=kind, intent=text, name=name, data=data),
        data,
    )


# ------------------------------------------------------------ 内容检查


def test_banned_word_replaces_whole_message():
    from ATRI.system.agent.config import config

    config.set("outbound_banned_words", ["坏词"])
    config.set("outbound_fallback_text", "这个话题不能聊。")
    job, data = _job("这里有坏词")

    _run(job)

    assert data.sender.payloads == ["这个话题不能聊。"]
    assert data.current_history.responses == ["这个话题不能聊。"]


def test_banned_word_writes_trace_note():
    from ATRI import trace
    from ATRI.system.agent.config import config

    config.set("outbound_banned_words", ["坏词"])
    config.set("outbound_fallback_text", "不聊这个")
    recorder = trace.new(service="test")
    job, data = _job("这里有坏词")

    _run(job, recorder)

    assert data.sender.payloads == ["不聊这个"]
    assert any(
        note["kind"] == "outbound" and note["action"] == "banned_word"
        for note in recorder.notes
    )


def test_normal_message_unaffected():
    from ATRI.system.agent.config import config

    config.set("outbound_banned_words", ["坏词"])
    config.set("outbound_fallback_text", "不聊")
    job, data = _job("今天天气不错")

    _run(job)

    assert data.sender.payloads == ["今天天气不错"]
    assert data.current_history.responses == ["今天天气不错"]


def test_banned_word_in_markdown_falls_back_to_text():
    from ATRI.system.agent.config import config

    config.set("outbound_banned_words", ["坏词"])
    config.set("outbound_fallback_text", "不聊这个")
    job, data = _job("正文里有坏词", kind="markdown")

    _run(job)

    assert data.sender.payloads == ["不聊这个"]


# ------------------------------------------------------------ 前缀


def test_prefix_applied_once():
    from ATRI.system.agent.config import config

    config.set("outbound_prefix", "ATRI：")
    job, data = _job("你好")

    _run(job)

    assert data.sender.payloads == ["ATRI：你好"]
    assert data.current_history.responses == ["ATRI：你好"]


# ------------------------------------------------------------ 插件装饰器


def test_decorator_can_rewrite_messages():
    def shout(_job, messages):
        return [message.upper() for message in messages]

    register_outbound_decorator(shout)
    job, data = _job("hello")

    _run(job)

    assert data.sender.payloads == ["HELLO"]


def test_async_decorator_is_awaited():
    async def add_tail(_job, messages):
        return [message + "!" for message in messages]

    register_outbound_decorator(add_tail)
    job, data = _job("hello")

    _run(job)

    assert data.sender.payloads == ["hello!"]


def test_broken_decorator_does_not_drop_message():
    def boom(_job, _messages):
        raise RuntimeError("坏插件")

    register_outbound_decorator(boom)
    job, data = _job("hello")

    _run(job)

    assert data.sender.payloads == ["hello"]
