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
