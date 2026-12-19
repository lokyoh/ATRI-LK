import asyncio

from ATRI.adapter.channel import SENT


class _FakeSender:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, message):
        self.sent.append(str(message))
        return SENT


class _FakeHistory:
    def __init__(self):
        self.responses: list[str] = []

    def add_response(self, text):
        self.responses.append(str(text))


def test_long_reply_keeps_tail_with_notice():
    from ATRI.system.agent.agent import reply_pipeline as rp

    text = "".join(f"第{i}句。" for i in range(800))
    before = rp.reply_truncated_count()
    messages = rp.parse_messages(text, "", count=1)

    assert 1 < len(messages) <= rp.MAX_MESSAGES
    assert messages[-1].endswith(rp.TRUNCATE_NOTICE)
    assert rp.reply_truncated_count() == before + 1


def test_count_is_soft_limit_and_tail_is_sent():
    from ATRI.system.agent.agent import reply_pipeline as rp

    per = rp._reply_max_chars()
    text = ("甲" * (per - 1)) + "。" + ("乙" * (per - 1)) + "。"

    messages = rp.parse_messages(text, "", count=1)

    assert len(messages) == 2
    assert "乙" in messages[-1]


def test_short_messages_still_respect_count():
    from ATRI.system.agent.agent import reply_pipeline as rp

    messages = rp.parse_messages('{"messages": ["一", "二"]}', "", count=1)

    assert messages == ["一二"]


def test_degrade_path_sends_all_parts_and_history_matches():
    from ATRI.system.agent.agent import reply_pipeline as rp
    from ATRI.system.agent.agent.function_calling import FunctionCallingData
    from ATRI.system.agent.agent.functions.chat import SendMessageFunctionCalling

    per = rp._reply_max_chars()
    sender = _FakeSender()
    history = _FakeHistory()
    data = FunctionCallingData(
        sender_id="",
        chat_id="1",
        sender=sender,
        data={"intent": "甲" * (per * 8)},
        current_history=history,
    )

    asyncio.run(SendMessageFunctionCalling.call(data))

    assert len(sender.sent) > 1
    assert sender.sent == history.responses
    assert any(rp.TRUNCATE_NOTICE in item for item in sender.sent)
