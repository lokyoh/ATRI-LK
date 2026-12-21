"""ActionExecutor / ChatOutbox（计划 3.3，无返回值调用并行化）。"""

import asyncio
import time

import pytest

from ATRI.system.agent.agent.action_executor import ActionExecutor
from ATRI.system.agent.agent.function_calling import (
    FunctionCalling,
    FunctionCallingData,
    FunctionCallingManager,
)
from ATRI.system.agent.agent.function_permission import FunctionScope
from ATRI.system.agent.agent.outbox import ChatOutbox

ORDER: list[str] = []


class _SlowData(FunctionCalling):
    function_name = "slow_data"
    scope = FunctionScope.CHAT
    description = "测试用：慢数据调用"

    @staticmethod
    async def call(data: FunctionCallingData):
        ORDER.append("slow_data")
        await asyncio.sleep(0.4)
        return "data"


class _OtherData(FunctionCalling):
    function_name = "other_data"
    scope = FunctionScope.CHAT
    description = "测试用：另一个慢数据调用"

    @staticmethod
    async def call(data: FunctionCallingData):
        ORDER.append("other_data")
        await asyncio.sleep(0.4)
        return "other"


class _SerialData(FunctionCalling):
    function_name = "serial_data"
    scope = FunctionScope.CHAT
    parallel_safe = False
    description = "测试用：不可并发的数据调用"

    @staticmethod
    async def call(data: FunctionCallingData):
        ORDER.append("serial")
        await asyncio.sleep(0.1)
        return "serial"


class _FakeSay(FunctionCalling):
    function_name = "say"
    aliases = ("send_message",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False

    @staticmethod
    async def call(data: FunctionCallingData):
        ORDER.append(f"say:{data.data.get('msg')}")
        await asyncio.sleep(0.2)
        return None


class _FakeSide(FunctionCalling):
    function_name = "fake_side"
    scope = FunctionScope.CHAT
    returns_data = False

    @staticmethod
    async def call(data: FunctionCallingData):
        ORDER.append("side")
        return "ignored"


class _FakeStatefulData(FunctionCalling):
    function_name = "stateful_data"
    scope = FunctionScope.CHAT
    returns_data = True
    side_effect = True
    parallel_safe = False

    @staticmethod
    async def call(data: FunctionCallingData):
        ORDER.append("stateful_data")
        return "ok"


class _FailingSide(FunctionCalling):
    function_name = "failing_side"
    scope = FunctionScope.CHAT
    returns_data = False

    @staticmethod
    async def call(data: FunctionCallingData):
        raise RuntimeError("boom")


class _BrokenMd(FunctionCalling):
    function_name = "md"
    aliases = ("send_md_message",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False

    @staticmethod
    async def call(data: FunctionCallingData):
        return "发送失败,请勿再次尝试"


@pytest.fixture
def registry(monkeypatch):
    """隔离注册表：只保留本文件声明的功能，测试结束自动还原。"""
    monkeypatch.setattr(FunctionCallingManager, "function_calling", {})
    monkeypatch.setattr(FunctionCallingManager, "alias_index", {})
    monkeypatch.setattr(FunctionCallingManager, "_alias_warned", set())
    for func in (
        _SlowData,
        _OtherData,
        _SerialData,
        _FakeSay,
        _FakeSide,
        _FakeStatefulData,
        _FailingSide,
        _BrokenMd,
    ):
        FunctionCallingManager.register(func)
    ORDER.clear()
    yield
    ORDER.clear()


def _ctx(sender=None) -> FunctionCallingData:
    return FunctionCallingData(sender_id="", chat_id="", sender=sender, data={})


def _call(name: str, **args) -> dict:
    return {"function": name, "args": args, "line": 1}


def test_data_calls_run_concurrently(registry):
    async def main():
        executor = ActionExecutor()
        started = time.perf_counter()
        result = await executor.run([_call("slow_data"), _call("other_data")], _ctx())
        elapsed = time.perf_counter() - started
        return result, elapsed

    result, elapsed = asyncio.run(main())

    assert elapsed < 0.75, f"两个 0.4s 调用应并发完成，实际 {elapsed:.2f}s"
    assert result.keep_thinking is True
    # gather 的结果按调用顺序回填
    assert result.feedback == [
        "调用slow_data成功,返回:data",
        "调用other_data成功,返回:other",
    ]


def test_parallel_unsafe_data_runs_serially(registry):
    async def main():
        executor = ActionExecutor()
        return await executor.run([_call("serial_data"), _call("serial_data")], _ctx())

    asyncio.run(main())
    assert ORDER == ["serial", "serial"]


def test_side_effect_result_is_not_fed_back(registry):
    result = asyncio.run(ActionExecutor().run([_call("fake_side")], _ctx()))
    assert result.feedback == ["调用fake_side完成"]
    assert result.keep_thinking is False
    assert result.started_side_effects == 1


def test_side_effect_failure_is_silent(registry):
    result = asyncio.run(ActionExecutor().run([_call("failing_side")], _ctx()))
    assert result.feedback == []
    assert result.keep_thinking is False


def test_say_submits_to_outbox_without_blocking(registry):
    sender = _FakeChatSender()

    async def main():
        outbox = ChatOutbox()
        executor = ActionExecutor(outbox=outbox)
        started = time.perf_counter()
        result = await executor.run(
            [_call("send_message", intent="一"), _call("say", intent="二")],
            _ctx(sender),
        )
        elapsed = time.perf_counter() - started
        assert elapsed < 0.15, "say 入队后应立即返回，不应等渲染完成"
        assert result.feedback == ["调用say完成", "调用say完成"]
        assert result.keep_thinking is False
        await outbox.drain()
        return outbox

    outbox = asyncio.run(main())
    # 旧名与规范名都归一为 say，顺序与模型输出一致
    assert outbox.submitted_count == 2
    assert outbox.pending == 0
    # 没有 ATRI_CHAT 时降级为 intent 直发
    assert list(outbox.sent) == ["一", "二"]


def test_say_does_not_block_data_call(registry):
    sender = _FakeChatSender()

    async def main():
        outbox = ChatOutbox()
        executor = ActionExecutor(outbox=outbox)
        started = time.perf_counter()
        result = await executor.run(
            [_call("say", intent="边想边说"), _call("slow_data")], _ctx(sender)
        )
        elapsed = time.perf_counter() - started
        await outbox.drain()
        return result, elapsed, outbox

    result, elapsed, outbox = asyncio.run(main())
    # say 只是入队；数据调用照常跑完并回填
    assert elapsed < 0.6
    assert "调用slow_data成功,返回:data" in result.feedback
    assert result.keep_thinking is True
    assert "边想边说" in outbox.sent
    assert "调用say完成" in result.feedback


class _FakeChatSender:
    """最小发送通道：记录真实发出的文本与条数。"""

    mtype = 0

    def __init__(self):
        self.payloads: list[str] = []
        self.sent_count = 0
        self.md_refs: list = []

    async def send(self, message):
        self.payloads.append(str(message))
        self.sent_count += 1


class _FakeHistory:
    def __init__(self):
        self.responses: list[str] = []

    def add_response(self, response):
        self.responses.append(str(response))


def test_outbox_end_to_end_with_real_say(registry):
    """真实 `say` 经 Outbox：没有 ATRI_CHAT 时降级为 intent 直发，保序且历史落定。"""
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()
    sender = _FakeChatSender()
    history = _FakeHistory()
    ctx = FunctionCallingData(
        sender_id="",
        chat_id="100",
        sender=sender,
        data={},
        current_history=history,
    )

    async def main():
        outbox = ChatOutbox()
        executor = ActionExecutor(outbox=outbox)
        await executor.run(
            [
                _call("say", intent="第一句"),
                _call("send_message", intent="第二句"),
                _call("say", intent="第三句"),
            ],
            ctx,
        )
        assert sender.sent_count == 0, "入队后不应立即发送"
        await outbox.drain()
        return outbox

    outbox = asyncio.run(main())
    assert sender.payloads == ["第一句", "第二句", "第三句"]
    assert sender.sent_count == 3
    assert history.responses == ["第一句", "第二句", "第三句"]
    assert outbox.pending == 0


def test_outbox_string_failure_does_not_count_as_sent(registry, monkeypatch):
    async def main():
        outbox = ChatOutbox()
        executor = ActionExecutor(outbox=outbox)
        await executor.run([_call("md", intent="卡片")], _ctx())
        await outbox.drain()
        return outbox

    outbox = asyncio.run(main())
    assert "上一条消息没有发出去" in outbox.poll_feedback()


def test_outbox_close_cancels_pending_jobs(registry):
    sender = _FakeChatSender()

    async def main():
        outbox = ChatOutbox()
        executor = ActionExecutor(outbox=outbox)
        await executor.run([_call("say", intent="还来得及吗")], _ctx(sender))
        # 渲染/发送在真实链路上是异步的；立刻 close 应能取消未完成的 worker
        await outbox.close()
        return outbox

    outbox = asyncio.run(main())
    # 关闭后没有悬挂 worker；未执行的 job 留在 pending
    assert outbox._worker is None
    assert outbox.pending >= 1


def test_outbox_drain_waits_for_all_jobs(registry):
    sender = _FakeChatSender()

    async def main():
        outbox = ChatOutbox(job_timeout=2.0)
        executor = ActionExecutor(outbox=outbox)
        await executor.run([_call("say", intent="a")], _ctx(sender))
        await outbox.drain()
        return outbox

    outbox = asyncio.run(main())
    assert outbox.sent == ["a"]
    assert outbox.done_count == 1


def test_outbox_full_is_reported(registry):
    sender = _FakeChatSender()

    async def main():
        outbox = ChatOutbox(max_queue=1)
        executor = ActionExecutor(outbox=outbox)
        result = await executor.run(
            [_call("say", intent="a"), _call("say", intent="b")], _ctx(sender)
        )
        await outbox.drain()
        return result

    result = asyncio.run(main())
    assert any("发言过多" in item for item in result.feedback)


def test_max_side_effects_limits_calls(registry):
    calls = [_call("fake_side") for _ in range(5)]
    result = asyncio.run(ActionExecutor(max_side_effects=2).run(calls, _ctx()))
    assert result.started_side_effects == 2
    assert sum("调用次数过多" in item for item in result.feedback) == 3


def test_max_side_effects_counts_across_rounds(registry):
    """executor 跨轮复用：第二轮不能重新获得完整配额。"""

    async def main():
        executor = ActionExecutor(max_side_effects=2)
        first = await executor.run([_call("fake_side")], _ctx())
        second = await executor.run([_call("fake_side")], _ctx())
        third = await executor.run([_call("fake_side")], _ctx())
        return first, second, third

    first, second, third = asyncio.run(main())
    assert first.started_side_effects == 1
    assert second.started_side_effects == 1
    assert third.started_side_effects == 0
    assert any("调用次数过多" in item for item in third.feedback)


def test_stateful_data_call_counts_against_side_effect_limit(registry):
    """returns_data=True 但声明 side_effect 的调用同样消耗配额。"""
    result = asyncio.run(
        ActionExecutor(max_side_effects=2).run(
            [_call("stateful_data") for _ in range(4)], _ctx()
        )
    )
    assert result.started_side_effects == 2
    assert ORDER.count("stateful_data") == 2
    assert sum("调用次数过多" in item for item in result.feedback) == 2
    assert sum("调用stateful_data成功" in item for item in result.feedback) == 2


def test_plan_repeated_calls_blocked_by_side_effect_limit(monkeypatch):
    """单轮重复调 plan 超过上限时被拦截，且成功调用仍回填结果。"""
    from ATRI.system.agent.agent import life as life_module
    from ATRI.system.agent.agent.function_calling import register_function_calling

    class _FakeLife:
        def plan(self, target):
            return []

    monkeypatch.setattr(life_module, "get_life_system", lambda: _FakeLife())
    register_function_calling()
    result = asyncio.run(
        ActionExecutor(max_side_effects=2).run(
            [_call("plan", action="show") for _ in range(4)], _ctx()
        )
    )
    assert result.started_side_effects == 2
    assert sum("调用次数过多" in item for item in result.feedback) == 2
    assert sum("调用plan成功" in item for item in result.feedback) == 2


def test_data_call_timeout_is_fed_back(registry):
    class _Hang(FunctionCalling):
        function_name = "hang"
        scope = FunctionScope.CHAT

        @staticmethod
        async def call(data):
            await asyncio.sleep(5)
            return "never"

    FunctionCallingManager.register(_Hang)
    result = asyncio.run(ActionExecutor(data_timeout=0.2).run([_call("hang")], _ctx()))
    assert result.feedback == ["调用hang超时,请勿再次调用"]
    assert result.keep_thinking is True


def test_truncated_output_asks_to_shorten_not_rewrite_format(registry):
    """finish_reason=length 时回填「拆短」，不能把截断当格式错误。"""
    result = asyncio.run(
        ActionExecutor().run(
            [],
            _ctx(),
            ["第 1 行不是完整的功能调用"],
            truncated=True,
        )
    )
    assert result.keep_thinking is True
    assert len(result.feedback) == 1
    assert "截断" in result.feedback[0]
    assert "更短" in result.feedback[0]
    assert "无法解析" not in result.feedback[0]
    assert "按格式重写" not in result.feedback[0]


def test_declared_flags_on_builtins():
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()
    say = FunctionCallingManager.function_calling["say"]
    recall = FunctionCallingManager.function_calling["recall"]
    assert say.returns_data is False
    assert say.parallel_safe is False
    assert recall.returns_data is True
    assert recall.parallel_safe is True
    for name in ("plan", "wear", "home", "go"):
        func = FunctionCallingManager.function_calling[name]
        assert func.returns_data is True, name
        assert func.side_effect is True, name
    assert FunctionCallingManager.function_calling["where"].side_effect is False


def test_say_args_are_intent_based():
    """P5：say 的入口参数是 intent，不再是最终台词 msg。"""
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()
    names = [arg.name for arg in FunctionCallingManager.function_calling["say"].args]
    assert names == ["intent", "tone", "count", "at", "voice"]

    md = FunctionCallingManager.function_calling["md"]
    md_names = [arg.name for arg in md.args]
    assert "intent" in md_names and "msg" not in md_names

    face = FunctionCallingManager.function_calling["face"]
    face_names = [arg.name for arg in face.args]
    assert "intent" in face_names and "meme" not in face_names

    assert "say_exact" in FunctionCallingManager.function_calling
    assert FunctionCallingManager.function_calling["say_exact"].returns_data is False
