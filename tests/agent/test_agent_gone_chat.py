"""「发不出去」的证据只能来自平台群列表，不能来自错误码。

实际日志：

```
WARNING agent >> 发送到会话 100000001 失败：<ActionFailed: 400, code=11255,
        message=请求的资源不存在(用户/群已注销)>
```

一开始把 ``11255`` 当成「群没了」，于是把这个会话永久拉黑——但群其实好好的：
任务创建时没记下 ``bot_id``（字段存的是空串），到点回退到 ``bots[0]``，
挑了一个不在这个群里的 bot，平台才回「请求的资源不存在」。

所以现在的规则：

- ``looks_like_gone`` 只作**线索**，决定日志措辞与是否值得核实；
- 核实靠 ``verify_chat_alive``：这个 bot 的群列表里到底有没有这个群；
- 只有平台自己都说「没这个群」才 ``mark_chat_gone``；
- 「群在、但这个 bot 发不进去」要如实说出来，而不是记成「群没了」。
"""

import asyncio

import pytest


def _sender():
    from ATRI.system.agent.agent import sender

    return sender


def _task():
    from ATRI.system.agent.agent import task

    return task


@pytest.fixture(autouse=True)
def clean_gone():
    s = _sender()
    s.clear_chat_gone()
    yield
    s.clear_chat_gone()


class ActionFailedError(Exception):
    """模拟 OneBot 的 ActionFailed（带 code 与 message）。"""

    def __init__(self, code=11255, message="请求的资源不存在(用户/群已注销)"):
        super().__init__(f"<ActionFailed: 400, code={code}, message={message}>")
        self.code = code
        self.info = {"code": code, "message": message}


# ------------------------------------------------- 错误码只当线索


def test_looks_like_gone_by_code():
    assert _sender().looks_like_gone(ActionFailedError(11255)) is True


def test_looks_like_gone_by_message():
    """有些适配器只给文案，不带 code。"""
    assert (
        _sender().looks_like_gone(Exception("请求的资源不存在(用户/群已注销)")) is True
    )


@pytest.mark.parametrize(
    "message", ["群已解散", "机器人已被移出", "not in group", "群不存在"]
)
def test_looks_like_gone_recognises_common_phrasings(message):
    assert _sender().looks_like_gone(Exception(message)) is True


@pytest.mark.parametrize(
    "message", ["网络超时", "connection reset", "rate limited", "unknown error"]
)
def test_transient_errors_are_not_gone(message):
    """网络问题值得重试，不能误判成「群没了」而永久拉黑。"""
    assert _sender().looks_like_gone(Exception(message)) is False


def test_without_code_attr_is_safe():
    class NoCodeError(Exception):
        pass

    assert _sender().looks_like_gone(NoCodeError("随便什么")) is False


def test_handles_weird_code():
    exc = Exception("x")
    exc.code = "not-a-number"

    assert _sender().looks_like_gone(exc) is False


# ------------------------------------------------- 核实群列表


def _onebot_bot(groups):
    """构造一个能过 isinstance 检查的 OneBot bot，只实现 get_group_list。"""
    from nonebot.adapters.onebot.v11 import Bot as OneBotBot

    bot = object.__new__(OneBotBot)

    async def get_group_list():
        if isinstance(groups, BaseException):
            raise groups
        return groups

    bot.get_group_list = get_group_list
    return bot


def test_verify_true_when_group_present():
    bot = _onebot_bot([{"group_id": 100000001}, {"group_id": 1}])

    assert asyncio.run(_sender().verify_chat_alive(bot, "100000001")) is True


def test_verify_false_when_group_absent():
    bot = _onebot_bot([{"group_id": 1}])

    assert asyncio.run(_sender().verify_chat_alive(bot, "100000001")) is False


def test_verify_none_when_query_fails():
    """查不了就说查不了，不能猜成「不在群里」。"""
    bot = _onebot_bot(Exception("接口没权限"))

    assert asyncio.run(_sender().verify_chat_alive(bot, "100000001")) is None


def test_verify_none_for_non_onebot():
    assert asyncio.run(_sender().verify_chat_alive(object(), "100000001")) is None


# ------------------------------------------------------- 会话状态记录


def test_mark_and_query():
    s = _sender()

    s.mark_chat_gone("100000001")

    assert s.is_chat_gone("100000001") is True
    assert s.is_chat_gone("111") is False


def test_clear_single_and_all():
    s = _sender()
    s.mark_chat_gone("a")
    s.mark_chat_gone("b")

    s.clear_chat_gone("a")
    assert s.is_chat_gone("a") is False
    assert s.is_chat_gone("b") is True

    s.clear_chat_gone()
    assert s.is_chat_gone("b") is False


def test_int_and_str_ids_are_the_same_chat():
    s = _sender()
    s.mark_chat_gone(100000001)

    assert s.is_chat_gone("100000001") is True


# ------------------------------------------- send_to_chat 的判定


class FakeBot:
    self_id = "3000000001"

    def __init__(self, exc=None):
        self.exc = exc
        self.sent = []

    async def send_group_msg(self, **kwargs):
        if self.exc is not None:
            raise self.exc
        self.sent.append(kwargs)


def _patch_verify(monkeypatch, s, alive):
    async def fake(bot, chat_id):
        return alive

    monkeypatch.setattr(s, "verify_chat_alive", fake)


def test_send_marks_gone_only_when_group_really_absent(monkeypatch):
    """平台群列表里没有这个群，才记成不可用。"""
    s = _sender()
    _patch_verify(monkeypatch, s, False)

    ok = asyncio.run(s.send_to_chat(FakeBot(ActionFailedError()), "100000001", "你好"))

    assert ok is False
    assert s.is_chat_gone("100000001") is True


def test_send_does_not_mark_when_group_still_there(monkeypatch):
    """群还在、只是这个 bot 发不进去 —— 不能把会话拉黑。"""
    s = _sender()
    _patch_verify(monkeypatch, s, True)

    ok = asyncio.run(s.send_to_chat(FakeBot(ActionFailedError()), "100000001", "你好"))

    assert ok is False
    assert s.is_chat_gone("100000001") is False


def test_send_does_not_mark_when_verify_unknown(monkeypatch):
    """核实不了（QQ 官方没有群列表这类情况）也不许猜。"""
    s = _sender()
    _patch_verify(monkeypatch, s, None)

    asyncio.run(s.send_to_chat(FakeBot(ActionFailedError()), "100000001", "你好"))

    assert s.is_chat_gone("100000001") is False


def test_send_does_not_mark_on_transient(monkeypatch):
    """网络抖动不该把会话永久拉黑，也不该为此白查一次群列表。"""
    s = _sender()
    called = {"verify": False}

    async def fake(bot, chat_id):
        called["verify"] = True
        return False

    monkeypatch.setattr(s, "verify_chat_alive", fake)

    ok = asyncio.run(
        s.send_to_chat(FakeBot(Exception("网络超时")), "100000001", "你好")
    )

    assert ok is False
    assert s.is_chat_gone("100000001") is False
    assert called["verify"] is False, "不是「像没了」的错误就不必去查群列表"


def test_send_success_is_quiet():
    bot = FakeBot()

    assert asyncio.run(_sender().send_to_chat(bot, "100000001", "你好")) is True
    assert bot.sent and str(bot.sent[0]["group_id"]) == "100000001"


# ------------------------------------------------ 定时任务据此跳过


def test_task_skips_gone_chat(monkeypatch):
    """已确认不可用的会话，不必再唤起 Agent 白跑一轮。"""
    t = _task()
    s = _sender()
    s.mark_chat_gone("100000001")
    called = {"run": False}

    async def fake_run(*args, **kwargs):
        called["run"] = True

    monkeypatch.setattr(t, "_run_agent", fake_run)

    asyncio.run(
        t._send(
            {
                "id": "x",
                "name": "提醒",
                "chat_id": "100000001",
                "message": "起床",
                "bot_id": "3000000001",
            }
        )
    )

    assert called["run"] is False, "会话已失效时不该再唤起 Agent"


def test_task_logs_honest_message_when_send_fails():
    """发不出去时日志不能只写「已唤起 Agent」。"""
    import inspect

    source = inspect.getsource(_task()._send)

    assert "本次内容没有发出" in source
    assert "is_chat_gone" in source or "_gone" in source
