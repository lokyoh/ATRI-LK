"""显式跳过发送：模型调用 ``skip(reason=...)`` 结束本轮且不发送任何消息。"""

import asyncio
from types import SimpleNamespace

import pytest


def _register():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )

    if "skip" not in FunctionCallingManager.function_calling:
        register_function_calling()


def test_skip_is_essential_chat_tool():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingEssentialError,
        FunctionCallingManager,
    )

    _register()
    cls = FunctionCallingManager.function_calling["skip"]

    assert cls.essential is True
    assert cls.returns_data is False
    assert cls.parallel_safe is False
    assert cls.scope.value == "chat"
    assert "skip" in FunctionCallingManager.get_available()
    with pytest.raises(FunctionCallingEssentialError):
        FunctionCallingManager.set_manually_enabled("skip", False)


def test_skip_marks_sender_and_records_event(monkeypatch):
    from ATRI.system.agent.agent import telemetry as telemetry_mod
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.sender import ChatSender

    _register()
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        telemetry_mod.telemetry,
        "record",
        lambda event, **fields: events.append((event, fields)),
    )
    sender = ChatSender()
    data = FunctionCallingData("", "c1", sender, {"reason": "不想回"}, None)

    asyncio.run(FunctionCallingManager.call("skip", data))

    assert sender.skipped is True
    assert sender.skip_reason == "不想回"
    assert sender.sent_count == 0
    assert events == [("skip", {"chat_id": "c1", "reason": "不想回"})]


def test_executor_skip_wins_over_same_round_calls():
    from ATRI.system.agent.agent.action_executor import ActionExecutor
    from ATRI.system.agent.agent.function_calling import FunctionCallingData
    from ATRI.system.agent.agent.outbox import ChatOutbox
    from ATRI.system.agent.agent.sender import ChatSender

    _register()

    async def main():
        outbox = ChatOutbox()
        sender = ChatSender()
        ctx = FunctionCallingData("", "c1", sender, {}, None)
        result = await ActionExecutor(outbox=outbox).run(
            [
                {"function": "say", "args": {"intent": "hi"}},
                {"function": "skip", "args": {"reason": "不想说"}},
                {"function": "skip", "args": {"reason": "第二条"}},
            ],
            ctx,
        )
        return result, outbox, sender

    result, outbox, sender = asyncio.run(main())

    assert result.keep_thinking is False
    assert result.feedback == ["调用skip完成"]
    assert result.started_side_effects == 0
    assert [item.name for item in result.results] == ["skip"]
    assert outbox.submitted_count == 0
    assert sender.skipped is True
    assert sender.skip_reason == "不想说"


def test_skip_is_not_blocked_by_side_effect_quota():
    from ATRI.system.agent.agent.action_executor import ActionExecutor
    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingData,
        FunctionCallingManager,
    )
    from ATRI.system.agent.agent.function_permission import FunctionScope

    _register()

    class _Side(FunctionCalling):
        function_name = "__skip_quota_side__"
        scope = FunctionScope.CHAT
        returns_data = False

        @staticmethod
        async def call(data):
            return None

    FunctionCallingManager.register(_Side)
    try:
        ctx = FunctionCallingData("", "c1", SimpleNamespace(), {}, None)

        async def main():
            executor = ActionExecutor(max_side_effects=1)
            first = await executor.run(
                [{"function": _Side.function_name, "args": {}}], ctx
            )
            second = await executor.run(
                [
                    {
                        "function": "skip",
                        "args": {"reason": "配额已用完也要能跳过"},
                    }
                ],
                ctx,
            )
            return first, second

        first, second = asyncio.run(main())
    finally:
        FunctionCallingManager.unregister(_Side.function_name)

    assert first.started_side_effects == 1
    assert second.keep_thinking is False
    assert any(item.name == "skip" for item in second.results)
    assert not any("调用次数过多" in line for line in second.feedback)
    assert ctx.sender.skipped is True


def _thinking_env(monkeypatch, responses):
    from ATRI.system.agent.agent.model import ChatArgs
    from ATRI.system.agent.agent.telemetry import telemetry as agent_telemetry
    from ATRI.system.agent.brain import chat_model, thinking

    _register()
    events: list[tuple[str, dict]] = []
    calls: list[list[str]] = []
    queue = list(responses)

    async def fake_call_agent(slot, messages, *args, **kwargs):
        calls.append(
            [
                "".join(part.content for part in msg.content.contents)
                for msg in messages.messages
            ]
        )
        return queue.pop(0)

    async def fake_get_prompt(self, *args, **kwargs):
        return "思考提示词"

    async def fake_get_history_prompt(self, *args, **kwargs):
        return "历史聊天记录"

    class _FakeOutbox:
        def __init__(self, *args, **kwargs):
            self.submitted_count = 0

        def poll_feedback(self):
            return []

        async def drain(self, timeout=30.0):
            return None

    class _FakeChatMessage:
        async def get_timely_messages_prompt(self, bot):
            return ""

    monkeypatch.setattr(
        thinking, "llm_manager", SimpleNamespace(call_agent=fake_call_agent)
    )
    monkeypatch.setattr(thinking.ThinkingModel, "get_prompt", fake_get_prompt)
    monkeypatch.setattr(
        thinking.ThinkingModel, "get_history_prompt", fake_get_history_prompt
    )
    monkeypatch.setattr(
        thinking.ThinkingModel, "get_system_prompt", lambda self, role="": "系统提示词"
    )
    monkeypatch.setattr(
        thinking, "get_user_info", lambda uid: SimpleNamespace(memory=[], profile="")
    )
    monkeypatch.setattr(thinking, "describe_relation", lambda user: "普通群友")
    monkeypatch.setattr(thinking, "get_state_prompt", lambda: "")
    monkeypatch.setattr(thinking, "get_user_group", lambda uid: "")
    monkeypatch.setattr(thinking, "bump_familiarity", lambda uid: None)
    monkeypatch.setattr(
        thinking,
        "settle_from_turn",
        lambda **kwargs: SimpleNamespace(mood=0.0, irritation=0.0),
    )
    monkeypatch.setattr(thinking, "ChatOutbox", _FakeOutbox)
    monkeypatch.setattr(chat_model, "build_context", lambda **kwargs: None)
    monkeypatch.setattr(
        agent_telemetry,
        "record",
        lambda event, **fields: events.append((event, fields)),
    )

    args = ChatArgs(
        bot=None,
        chat_id="c",
        user_id="u",
        skip_chat=False,
        skip_judgment=True,
        level="system",
    )
    history = SimpleNamespace(sender="u")
    sender = SimpleNamespace(sent_count=0, skipped=False, skip_reason="")
    model = thinking.ThinkingModel()
    chat_message = _FakeChatMessage()
    return model, args, history, chat_message, sender, calls, events


def test_thinking_skip_ends_without_send_or_forgot_send(monkeypatch):
    from ATRI.system.agent.llm import LLMResponse

    model, args, history, chat_message, sender, calls, events = _thinking_env(
        monkeypatch,
        [LLMResponse('skip(reason="不想回复")')],
    )

    asyncio.run(model.thinking(args, history, [], "", [], chat_message, sender))

    assert len(calls) == 1
    assert sender.skipped is True
    assert sender.skip_reason == "不想回复"
    assert sender.sent_count == 0
    assert any(event == "skip" for event, _ in events)
    turn = next(fields for event, fields in events if event == "turn")
    assert turn["skipped"] is True


def test_forgot_send_can_be_resolved_by_skip(monkeypatch):
    from ATRI.system.agent.llm import LLMResponse

    model, args, history, chat_message, sender, calls, _ = _thinking_env(
        monkeypatch,
        [
            LLMResponse("诶，我怎么把话写在正文里了"),
            LLMResponse('skip(reason="决定不回")'),
        ],
    )

    asyncio.run(model.thinking(args, history, [], "", [], chat_message, sender))

    assert len(calls) == 2
    assert "skip" in "\n".join(calls[1])
    assert sender.skipped is True
    assert sender.sent_count == 0
