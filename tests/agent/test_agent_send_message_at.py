"""``say(at=true)`` 要在正文前 @ 对话人。

难点有三个，每个都能让「看起来加了 @、实际谁也没 @ 到」：

1. **ID 用哪个**：QQ 官方的用户是 openid（``ROBOT1.0_...``）。``ChatArgs``
   不再把它解析成 lkbot 主账号，所以传下来的 `sender_id` 就是 openid；
   一旦被解析成数字，@ 谁也对不上。
2. **怎么构造**：QQ 适配器解析字符串用的正则是 ``\\<@(?P<id>\\w+)>``，openid
   里的 ``.`` ``-`` 匹配不上，拼字符串会被当普通文本再转义成
   ``&lt;@...&gt;``。必须用消息段。
3. **别把 @ 带进清洗**：``BotChatSender`` 会给模型的输出过
   ``clean_opening_text``，它对长度有 120 字上限，而 openid 本身就有 80+ 字符。

P5 之后，@ 不再由 `say.call` 直接发送，而是由 `ChatOutbox._send_text` 在
第一条最终文本前套 `_with_mention`。这里验证的就是真实发送路径。
"""

import asyncio

import pytest

UID = "ROBOT1.0_JJcUcNrCWCa0Rvu-II6x7KKwaR9Oc75ZzUT-GFT.cQyCUn2C9Dy-x-QGJ"


def _outbox():
    from ATRI.system.agent.agent.outbox import ChatOutbox

    return ChatOutbox(inter_message_delay=0)


@pytest.fixture(autouse=True)
def _clean_dedupe():
    """跨条去重按 chat_id 记录；测试之间必须清掉，否则相同台词会被丢弃。"""
    from ATRI.system.agent.agent.reply_pipeline import reset_recent

    reset_recent()
    yield
    reset_recent()


class FakeHistory:
    def __init__(self):
        self.responses = []

    def add_response(self, text):
        self.responses.append(text)


class FakeSender:
    """记录真正交给平台的东西。"""

    def __init__(self, mtype=0):
        self.mtype = mtype
        self.payloads = []
        self.sent_count = 0
        self.md_refs = []

    async def send(self, message):
        self.payloads.append(message)
        self.sent_count += 1


def _data(mtype=0, sender_id="2000000001", sender=None):
    from ATRI.system.agent.agent.function_calling import FunctionCallingData

    return FunctionCallingData(
        sender_id,
        "100000001",
        sender or FakeSender(mtype),
        {},
        FakeHistory(),
    )


def _send_text(text: str, *, at: bool, mtype=0, sender_id="2000000001", sender=None):
    """走 Outbox 的真实发送路径；没有 ATRI_CHAT 时会降级为 intent 直发。"""
    from ATRI.system.agent.agent.function_calling import register_function_calling
    from ATRI.system.agent.agent.outbox import ReplyJob

    register_function_calling()
    data = _data(mtype, sender_id, sender)
    # `_as_bool` 在 action_executor 里做；测试直接构造 job 时在这里归一
    from ATRI.system.agent.agent.action_executor import _as_bool

    job = ReplyJob(kind="text", intent=text, at=_as_bool(at), name="say", data=data)

    async def main():
        outbox = _outbox()
        await outbox.submit(job)
        await outbox.drain()
        return outbox

    asyncio.run(main())
    return data.sender, data


# ------------------------------------------------------------ 参数


def test_at_arg_is_declared_as_bool():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    args = {
        arg.name: arg for arg in FunctionCallingManager.function_calling["say"].args
    }
    assert args["at"].type == "bool"
    assert "intent" in args


# ------------------------------------------------------------ 不加 @


def test_no_at_by_default():
    sender, _ = _send_text("你好", at=False)

    assert sender.payloads == ["你好"]


@pytest.mark.parametrize("falsy", [False, "false", "0", "no", "", None])
def test_falsy_at_adds_nothing(falsy):
    sender, _ = _send_text("你好", at=falsy)

    assert sender.payloads == ["你好"]


# ------------------------------------------------ 加 @：OneBot


def test_onebot_uses_cq_at():
    sender, _ = _send_text("你好", at=True, mtype=0)

    payload = sender.payloads[0]
    assert [(s.type, s.data) for s in payload] == [
        ("at", {"qq": "2000000001"}),
        ("text", {"text": "你好"}),
    ]


def test_onebot_uses_the_id_it_was_given():
    """OneBot 认的是 QQ 号，传什么用什么。"""
    sender, _ = _send_text("你好", at=True, mtype=0, sender_id="2000000001")

    assert "qq=2000000001" in str(sender.payloads[0])


# ------------------------------------------------ 加 @：QQ 官方


def test_qq_uses_openid():
    """QQ 官方必须用 openid：拿解析后的数字 id 谁也不是。"""
    sender, _ = _send_text("你好", at=True, mtype=1, sender_id=UID)

    payload = sender.payloads[0]
    types = [s.type for s in payload]
    assert types == ["mention_user", "text"]
    assert payload[0].data["user_id"] == UID


def test_qq_mention_uses_openid_verbatim():
    sender, _ = _send_text("你好", at=True, mtype=1, sender_id=UID)

    assert sender.payloads[0][0].data["user_id"] == UID


def test_qq_uses_whatever_id_was_given():
    sender, _ = _send_text("你好", at=True, mtype=1, sender_id="42")

    assert sender.payloads[0][0].data["user_id"] == "42"


def test_qq_mention_renders_as_platform_syntax():
    """落地到平台时是 ``<@openid>``，而不是被转义的 ``&lt;@...&gt;``。"""
    sender, _ = _send_text("你好", at=True, mtype=1, sender_id=UID)

    content = sender.payloads[0].extract_content(escape_text=False)
    assert content.startswith(f"<@{UID}>")
    assert "&lt;" not in content


# ------------------------------------------------------ 历史


def test_history_records_text_without_mention():
    """历史里记她说的话，不记 @ —— @ 是平台动作。"""
    _, data = _send_text("你好", at=True, mtype=1, sender_id=UID)

    assert data.current_history.responses == ["你好"]
    assert UID not in str(data.current_history.responses)


# ------------------------------------------------------ 兜底


def test_empty_sender_id_sends_plain_text():
    """连 ID 都没有时退化成纯文本，而不是拼一个空 @。"""
    sender, _ = _send_text("你好", at=True, mtype=0, sender_id="")

    assert sender.payloads == ["你好"]


def test_mention_failure_does_not_block_sending(monkeypatch):
    """@ 构造失败也要把话发出去——@ 是锦上添花，不能因此丢消息。"""
    from ATRI.system.agent.agent import function_shared

    monkeypatch.setattr(function_shared, "_with_mention", lambda text, who, mtype: text)

    sender, _ = _send_text("你好", at=True, mtype=1, sender_id=UID)

    assert sender.payloads == ["你好"]


def test_at_only_on_the_first_message(monkeypatch):
    """分多条时只 @ 第一条，后续不再 @ 一次（否则刷屏）。"""
    from ATRI.system.agent.brain import chat_model

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        class R:
            pass

        resp = R()
        resp.content = '{"messages": ["第一句", "第二句"]}'
        return resp

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda *_: True)
    monkeypatch.setattr(chat_model.llm_manager, "call_agent", fake_call)

    from ATRI.system.agent.agent.function_calling import register_function_calling
    from ATRI.system.agent.agent.outbox import ReplyJob

    register_function_calling()
    data = _data(mtype=1, sender_id=UID)
    job = ReplyJob(
        kind="text", intent="说两句", at=True, count=2, name="say", data=data
    )

    async def main():
        outbox = _outbox()
        await outbox.submit(job)
        await outbox.drain()

    asyncio.run(main())
    assert len(data.sender.payloads) == 2
    assert [s.type for s in data.sender.payloads[0]] == ["mention_user", "text"]
    assert data.sender.payloads[1] == "第二句"
