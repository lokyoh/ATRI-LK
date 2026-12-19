"""发送通道契约（S3）。

验收点：

- 同一段 ``send_text`` 在 OneBot 与 QQ 官方两个适配器上都能发出去；
- QQ 官方 Markdown 卡片失败时自动回落纯文本，不丢消息；
- 结果只有三种：已发送 / 未发送 / 未知；
- 只有「确认未发送」才重试，超时按未知处理，避免重复发送。
"""

import asyncio

import pytest

from ATRI.adapter.channel import (
    BotChannel,
    Channel,
    MatcherChannel,
    SendOutcome,
    SendResult,
    is_sent,
    not_sent,
    outcome_of,
    sent,
)

CHAT_ID = "100000001"


@pytest.fixture(autouse=True)
def fast_retry(monkeypatch):
    """重试间隔不该拖慢测试。"""
    from ATRI.adapter import channel

    monkeypatch.setattr(channel, "RETRY_DELAY", 0)
    yield


class OneBotBot:
    """最小 OneBot：群号是数字。"""

    def __init__(self, *, fail_times=0, exc=None):
        self.calls = []
        self.fail_times = fail_times
        self.exc = exc or RuntimeError("网络超时")
        self.self_id = "1001"

    async def send_group_msg(self, *, group_id, message):
        self.calls.append(("send_group_msg", str(group_id), message))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.exc

    async def get_group_list(self):
        return [{"group_id": CHAT_ID}]


class QQBot:
    """最小 QQ 官方：群用 openid，文本走 post_group_messages。"""

    def __init__(self, *, fail_times=0, exc=None):
        self.calls = []
        self.fail_times = fail_times
        self.exc = exc or RuntimeError("网络超时")

    async def post_group_messages(self, *, group_openid, msg_type, content):
        self.calls.append(("post_group_messages", str(group_openid), content))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.exc

    async def send_to_group(self, *, group_openid, message):
        self.calls.append(("send_to_group", str(group_openid), message))
        raise RuntimeError("卡片发送失败")


class FakeMatcher:
    def __init__(self):
        self.payloads = []

    async def send(self, message):
        self.payloads.append(message)


# ------------------------------------------------------------ 结果类型


def test_send_result_truthiness_and_compat():
    assert sent()
    assert bool(sent()) is True
    assert not not_sent("失败")
    assert outcome_of(None) is SendOutcome.SENT
    assert outcome_of(True) is SendOutcome.SENT
    assert outcome_of(False) is SendOutcome.NOT_SENT
    assert is_sent(None) is True
    assert is_sent(SendResult(SendOutcome.UNKNOWN)) is False


def test_chat_sender_without_channel_is_not_sent():
    from ATRI.system.agent.agent.sender import ChatSender

    result = asyncio.run(ChatSender().send_text("你好"))

    assert result.outcome is SendOutcome.NOT_SENT
    assert result.error


# ------------------------------------------------------------ 两个适配器


def test_onebot_send_text_uses_group_api():
    bot = OneBotBot()
    channel = BotChannel(bot, CHAT_ID)

    result = asyncio.run(channel.send_text("你好"))

    assert result.sent
    assert bot.calls == [("send_group_msg", CHAT_ID, "你好")]


def test_qq_send_text_uses_post_group_messages(monkeypatch):
    from ATRI.system.agent.agent import sender

    monkeypatch.setattr(sender, "bot_mtype", lambda _bot: 1)
    bot = QQBot()
    channel = BotChannel(bot, CHAT_ID)

    result = asyncio.run(channel.send_text("你好"))

    assert result.sent
    assert bot.calls == [("post_group_messages", CHAT_ID, "你好")]


def test_matcher_channel_delegates_to_matcher():
    matcher = FakeMatcher()
    channel = MatcherChannel(matcher)

    assert asyncio.run(channel.send_text("你好")).sent
    assert matcher.payloads == ["你好"]


def test_empty_text_is_not_sent():
    matcher = FakeMatcher()

    result = asyncio.run(MatcherChannel(matcher).send_text("   "))

    assert result.outcome is SendOutcome.NOT_SENT
    assert matcher.payloads == []


# ------------------------------------------------------------ 重试


def test_not_sent_is_retried():
    bot = OneBotBot(fail_times=1)

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_text("你好"))

    assert result.sent
    assert len(bot.calls) == 2


def test_retry_gives_up_after_limit_and_reports_not_sent():
    bot = OneBotBot(fail_times=99)

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_text("你好"))

    assert result.outcome is SendOutcome.NOT_SENT
    # 首次 + 默认 2 次重试
    assert len(bot.calls) == 3


def test_timeout_is_unknown_and_not_retried():
    """超时可能已经送达；再发一遍就是两条。"""
    bot = OneBotBot(fail_times=1, exc=TimeoutError("timed out"))

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_text("你好"))

    assert result.outcome is SendOutcome.UNKNOWN
    assert len(bot.calls) == 1


def test_wrapped_adapter_timeout_is_unknown():
    """OneBot v11 把超时包成 NetworkError，真实环境不会直接抛 TimeoutError。"""
    bot = OneBotBot(
        fail_times=1, exc=RuntimeError("WebSocket call api send_group_msg timeout")
    )

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_text("你好"))

    assert result.outcome is SendOutcome.UNKNOWN
    assert len(bot.calls) == 1


def test_named_timeout_exception_is_unknown():
    class ReadTimeoutError(RuntimeError):
        pass

    bot = OneBotBot(fail_times=1, exc=ReadTimeoutError("read operation timed out"))

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_text("你好"))

    assert result.outcome is SendOutcome.UNKNOWN
    assert len(bot.calls) == 1


def test_chained_timeout_cause_is_unknown():
    class NetworkError(RuntimeError):
        pass

    cause = TimeoutError("inner")
    exc = NetworkError("outer")
    exc.__cause__ = cause
    bot = OneBotBot(fail_times=1, exc=exc)

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_text("你好"))

    assert result.outcome is SendOutcome.UNKNOWN
    assert len(bot.calls) == 1


def test_explicit_retries_override():
    bot = OneBotBot(fail_times=1)

    result = asyncio.run(BotChannel(bot, CHAT_ID).send("你好", retries=0))

    assert result.outcome is SendOutcome.NOT_SENT
    assert len(bot.calls) == 1


# ------------------------------------------------------------ Markdown 回落


def test_qq_markdown_falls_back_to_text(monkeypatch):
    from ATRI.system.agent.agent import sender

    monkeypatch.setattr(sender, "bot_mtype", lambda _bot: 1)
    bot = QQBot()
    channel = BotChannel(bot, CHAT_ID)

    result = asyncio.run(channel.send_markdown("# 标题\n\n正文"))

    assert result.sent
    assert result.detail == "markdown_fallback"
    kinds = [call[0] for call in bot.calls]
    assert kinds == ["send_to_group", "post_group_messages"]
    assert bot.calls[-1][2] == "# 标题\n\n正文"


def test_qq_markdown_timeout_does_not_fall_back(monkeypatch):
    """卡片超时可能已经送达；再发纯文本就是第二条。"""
    from ATRI.system.agent.agent import sender

    class TimeoutGroupBot(QQBot):
        async def send_to_group(self, *, group_openid, message):
            self.calls.append(("send_to_group", str(group_openid), message))
            raise TimeoutError("timed out")

    monkeypatch.setattr(sender, "bot_mtype", lambda _bot: 1)
    bot = TimeoutGroupBot()

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_markdown("# 标题\n\n正文"))

    assert result.outcome is SendOutcome.UNKNOWN
    assert [call[0] for call in bot.calls] == ["send_to_group"]


def test_onebot_markdown_timeout_does_not_fall_back(monkeypatch):
    async def fake_md_to_pic(_document):
        return "image.png"

    monkeypatch.setattr(
        "ATRI.system.htmlrender.md_to_pic", fake_md_to_pic, raising=False
    )
    bot = OneBotBot(fail_times=99, exc=TimeoutError("timed out"))

    result = asyncio.run(BotChannel(bot, CHAT_ID).send_markdown("# 标题"))

    assert result.outcome is SendOutcome.UNKNOWN
    # 一次图片发送超时；没有再补一条纯文本。
    assert len(bot.calls) == 1


def test_onebot_markdown_renders_image(monkeypatch):
    """OneBot 没有卡片，渲染成图片发。"""

    async def fake_md_to_pic(_document):
        return "image.png"

    monkeypatch.setattr(
        "ATRI.system.htmlrender.md_to_pic", fake_md_to_pic, raising=False
    )
    bot = OneBotBot()
    channel = BotChannel(bot, CHAT_ID)

    result = asyncio.run(channel.send_markdown("# 标题"))

    assert result.sent
    assert bot.calls and bot.calls[0][0] == "send_group_msg"


# ------------------------------------------------------------ 能力声明


def test_image_and_record_capabilities_are_explicit():
    class NoMedia(Channel):
        async def _send_once(self, message):  # pragma: no cover - 不会调用
            pass

    channel = NoMedia()
    assert channel.can_send_image() is False
    assert channel.can_send_record() is False
    assert asyncio.run(channel.send_image("x.png")).outcome is SendOutcome.NOT_SENT
    assert asyncio.run(channel.send_record("x.wav")).outcome is SendOutcome.NOT_SENT
