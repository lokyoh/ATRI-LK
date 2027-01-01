"""S7：上下文预算与摘要压缩。

历史先按条数截断，再按估算 token 数做第二道闸门：超出预算时较早的消息
压成摘要，最近一段保留原文；摘要失败/超时只留省略标记，绝不向上抛。
"""

import asyncio
from types import SimpleNamespace

import pytest

from ATRI.system.agent.agent.context import budget


@pytest.fixture(autouse=True)
def clear_summary_cache():
    budget.clear_cache()
    yield
    budget.clear_cache()


def _long(index: int, chars: int = 100) -> str:
    return f"消息{index}：" + "旧" * chars


async def test_under_budget_keeps_everything():
    messages = [_long(0), _long(1)]
    result = await budget.compress_history(messages, budget_tokens=10_000)

    assert result == messages
    assert budget.estimate_messages(result) <= 10_000


async def test_old_messages_are_replaced_by_summary():
    messages = [_long(index) for index in range(6)]
    seen: list[str] = []

    async def summarize(prompt: str) -> str:
        seen.append(prompt)
        return "更早聊了六件事。"

    result = await budget.compress_history(
        messages, budget_tokens=300, summarizer=summarize
    )

    assert result[-1] == messages[-1]
    assert "摘要" in result[0]
    assert "更早聊了六件事。" in result[0]
    assert len(seen) == 1
    # 旧消息进了摘要提示词，最新一条留给原文。
    assert messages[0] in seen[0]
    assert messages[-1] not in seen[0]
    assert budget.estimate_messages(result) <= 300


async def test_summary_failure_falls_back_to_ellipsis():
    messages = [_long(index) for index in range(4)]

    async def summarize(prompt: str) -> str:
        raise RuntimeError("模型挂了")

    result = await budget.compress_history(
        messages, budget_tokens=200, summarizer=summarize
    )

    assert result[0].startswith("[更早")
    assert "已省略" in result[0]
    assert result[-1] == messages[-1]
    assert budget.estimate_messages(result) <= 200


async def test_summary_timeout_falls_back_to_ellipsis():
    messages = [_long(index) for index in range(4)]

    async def slow(prompt: str) -> str:
        await asyncio.sleep(1)
        return "不该等到这里"

    result = await budget.compress_history(
        messages, budget_tokens=200, timeout=0.01, summarizer=slow
    )

    assert "已省略" in result[0]
    assert result[-1] == messages[-1]


async def test_single_oversized_message_is_truncated_to_budget():
    result = await budget.compress_history(["新" * 1000], budget_tokens=80)

    assert len(result) == 1
    assert result[0].endswith("新" * 10)
    assert budget.estimate_messages(result) <= 80


async def test_summary_is_cached_by_content(monkeypatch):
    calls = 0

    async def call_agent(*args, **kwargs):
        nonlocal calls
        calls += 1
        return SimpleNamespace(content="缓存摘要")

    fake_manager = SimpleNamespace(
        has_slot=lambda slot: True,
        call_agent=call_agent,
    )
    monkeypatch.setattr("ATRI.system.agent.llm.llm_manager", fake_manager)

    first = await budget._summarize("同样的旧消息", 1.0, "digest-1")
    second = await budget._summarize("同样的旧消息", 1.0, "digest-1")

    assert first == second == "缓存摘要"
    assert calls == 1


async def test_summary_without_model_degrades(monkeypatch):
    fake_manager = SimpleNamespace(has_slot=lambda slot: False)
    monkeypatch.setattr("ATRI.system.agent.llm.llm_manager", fake_manager)

    messages = [_long(index) for index in range(4)]
    result = await budget.compress_history(messages, budget_tokens=200)

    assert "已省略" in result[0]
    assert result[-1] == messages[-1]


async def test_get_history_messages_uses_budget(monkeypatch):
    from ATRI.system.agent.agent import history

    captured: list[list[str]] = []

    async def fake_compress(messages: list[str]) -> list[str]:
        captured.append(list(messages))
        return ["压缩后"]

    monkeypatch.setattr(history, "compress_history", fake_compress)

    result = await history.get_history_messages(None, [], ["a", "b"])

    assert result == ["压缩后"]
    assert captured == [["a", "b"]]


def test_llm_messages_budget_does_not_grow_across_21_rounds():
    """21 轮思考的反馈不能无上限堆积：保留首条，最近消息压在预算内。"""
    from ATRI.system.agent.llm.contents import (
        LLMContents,
        LLMMessage,
        LLMMessages,
    )

    messages = LLMMessages(budget_tokens=400, max_messages=20)
    first = LLMMessage("user", LLMContents().text("系统提示词"))
    messages.add_message(first)
    for round_index in range(21):
        messages.add_message(
            LLMMessage(
                "assistant",
                LLMContents().text(f"第{round_index}轮" + "思考" * 80),
            )
        )
        messages.add_message(
            LLMMessage("user", LLMContents().text(f"反馈{round_index}" + "结果" * 80))
        )

    assert len(messages.messages) <= 20
    assert messages.messages[0] is first
    total = sum(msg.token_estimate() for msg in messages.messages)
    assert total <= 400
    latest = messages.messages[-1].content.contents[0].content
    assert "反馈20" in latest


def _thinking_env(monkeypatch, responses):
    """构造一个隔离的 ThinkingModel.thinking 运行环境，记录每轮发给模型的消息。"""
    from types import SimpleNamespace

    from ATRI.system.agent.agent.model import ChatArgs
    from ATRI.system.agent.brain import chat_model, thinking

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

    args = ChatArgs(
        bot=None,
        chat_id="c",
        user_id="u",
        skip_chat=False,
        skip_judgment=True,
        level="system",
    )
    history = SimpleNamespace(sender="u")
    sender = SimpleNamespace(sent_count=0)
    model = thinking.ThinkingModel()
    chat_message = _FakeChatMessage()
    return thinking, model, args, history, chat_message, sender, calls


async def test_thinking_loop_limit_runs_exactly_limit_rounds(monkeypatch):
    from ATRI.system.agent.config import config
    from ATRI.system.agent.llm import LLMResponse

    previous = config.get("max_thinking_times")
    config.set("max_thinking_times", 5)
    try:
        thinking, model, args, history, chat_message, sender, calls = _thinking_env(
            monkeypatch,
            [LLMResponse("skills()") for _ in range(5)],
        )
        await model.thinking(
            args,
            history,
            [],
            "",
            [],
            chat_message,
            sender,
        )
    finally:
        config.set("max_thinking_times", previous)

    assert len(calls) == 5
    last_message = model.messages.messages[-1]
    assert "调用次数达到上限" in last_message.content.contents[0].content


async def test_thinking_truncated_output_gets_shorten_hint(monkeypatch):
    from ATRI.system.agent.llm import LLMResponse

    thinking, model, args, history, chat_message, sender, calls = _thinking_env(
        monkeypatch,
        [
            LLMResponse('say(intent="hi"', finish_reason="length"),
            LLMResponse("思考结束", finish_reason="stop"),
        ],
    )
    await model.thinking(args, history, [], "", [], chat_message, sender)

    assert len(calls) == 2
    second_round = "\n".join(calls[1])
    assert "截断" in second_round and "更短" in second_round
    assert "按格式重写" not in second_round
    assert "无法解析" not in second_round


def test_thinking_messages_use_context_budget():
    from ATRI.system.agent.brain.thinking import ThinkingModel
    from ATRI.system.agent.config import config

    model = ThinkingModel()
    assert model.messages.budget_tokens == int(config.get("context_budget_tokens"))


def test_llm_messages_keeps_latest_message_uncompressed():
    from ATRI.system.agent.llm.contents import (
        TRUNCATED_MARK,
        LLMContents,
        LLMMessage,
        LLMMessages,
    )

    messages = LLMMessages(budget_tokens=120)
    first = LLMMessage("user", LLMContents().text("提示"))
    latest = LLMMessage("user", LLMContents().text("超长内容" * 500))
    messages.add_message(first)
    messages.add_message(latest)

    assert len(messages.messages) == 2
    assert messages.messages[0] is first
    assert messages.messages[-1] is latest
    text = messages.messages[-1].content.contents[0].content
    assert TRUNCATED_MARK not in text
    assert text == "超长内容" * 500


def test_llm_messages_keeps_latest_function_feedback_when_budget_is_full():
    from ATRI.system.agent.llm.contents import (
        TRUNCATED_MARK,
        LLMContents,
        LLMMessage,
        LLMMessages,
    )

    messages = LLMMessages(budget_tokens=100)
    first = LLMMessage("user", LLMContents().text("系统提示词" * 100))
    feedback = LLMMessage(
        "user",
        LLMContents().text("调用lookup成功,返回:这是一条后续功能调用的完整结果" * 50),
    )
    messages.add_message(first)
    messages.add_message(feedback)

    assert messages.messages == [first, feedback]
    text = messages.messages[-1].content.contents[0].content
    assert TRUNCATED_MARK not in text
    assert "这是一条后续功能调用的完整结果" in text
