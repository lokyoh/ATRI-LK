from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from collections.abc import Awaitable, Callable

from ATRI.log import log

from ...llm.model import estimate_text_tokens

#: 最近这一比例预算内的消息保留原文；其余压缩。
KEEP_RATIO = 0.15
#: 配置缺失时的默认窗口，与 ``AgentConfig.context_budget_tokens`` 一致。
DEFAULT_BUDGET_TOKENS = 200000
#: 摘要调用的默认超时（秒）。
DEFAULT_SUMMARY_TIMEOUT = 8.0
#: 摘要缓存条数。上下文摘要按内容哈希复用，挡住同一轮里判定/思考的重复调用。
MAX_CACHE_ENTRIES = 64

_summary_cache: OrderedDict[str, str] = OrderedDict()


def clear_cache() -> None:
    """清空摘要缓存；主要给用例把状态隔离干净。"""
    _summary_cache.clear()


def estimate_messages(messages: list[str]) -> int:
    """估算一组消息的 token 数；换行也算一点开销。"""
    return sum(estimate_text_tokens(message) + 1 for message in messages)


def _fit_tail(text: str, budget: int) -> str:
    """把单条超长消息截到预算内，保留末尾（最新的信息）。"""
    if budget <= 0:
        return ""
    if estimate_text_tokens(text) <= budget:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = "…" + text[-middle:] if middle < len(text) else text
        if estimate_text_tokens(candidate) <= budget:
            low = middle
        else:
            high = middle - 1
    if low <= 0:
        return ""
    return "…" + text[-low:]


def _fit_head(text: str, budget: int) -> str:
    """摘要通常重点在前，超预算时从尾部截断。"""
    if budget <= 0:
        return ""
    if estimate_text_tokens(text) <= budget:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = text[:middle] + "…" if middle < len(text) else text
        if estimate_text_tokens(candidate) <= budget:
            low = middle
        else:
            high = middle - 1
    if low <= 0:
        return ""
    return text[:low] + "…"


def _split_recent(messages: list[str], keep_tokens: int) -> tuple[list[str], list[str]]:
    """从后往前凑出最近的一段原文；至少保留最新一条。"""
    if not messages:
        return [], []
    used = 0
    split = len(messages)
    for index in range(len(messages) - 1, -1, -1):
        cost = estimate_text_tokens(messages[index]) + 1
        if split != len(messages) and used + cost > keep_tokens:
            break
        used += cost
        split = index
    return messages[:split], messages[split:]


def _enforce_budget(messages: list[str], budget: int) -> list[str]:
    """最后一道保险：结果必须落在预算内。"""
    while len(messages) > 1 and estimate_messages(messages) > budget:
        messages.pop(0)
    if messages and estimate_messages(messages) > budget:
        # ``estimate_messages`` 给每条消息留了 1 token 的换行开销。
        messages[-1] = _fit_tail(messages[-1], budget - 1)
    return messages


async def _summarize(prompt: str, timeout: float, cache_key: str) -> str:
    """调用 ``summary`` 使用点；成功结果按内容哈希缓存。"""
    cached = _summary_cache.get(cache_key)
    if cached is not None:
        _summary_cache.move_to_end(cache_key)
        return cached

    from ...llm import llm_manager

    if not llm_manager.has_slot("summary"):
        raise RuntimeError("没有可用的总结模型")

    response = await asyncio.wait_for(
        llm_manager.call_agent(
            "summary",
            prompt,
            "Agent-上下文摘要",
            app_id="context-summary",
        ),
        timeout=timeout,
    )
    text = str(getattr(response, "content", "") or "").strip()
    if not text:
        raise RuntimeError("总结模型返回了空内容")

    _summary_cache[cache_key] = text
    _summary_cache.move_to_end(cache_key)
    while len(_summary_cache) > MAX_CACHE_ENTRIES:
        _summary_cache.popitem(last=False)
    return text


async def compress_history(
    messages: list[str],
    *,
    budget_tokens: int | None = None,
    keep_ratio: float = KEEP_RATIO,
    timeout: float | None = None,
    summarizer: Callable[[str], Awaitable[str]] | None = None,
) -> list[str]:
    """把历史消息压到 token 预算内。

    :param messages: 从旧到新的历史文本。
    :param budget_tokens: 预算；``None`` 时读 ``context_budget_tokens``。
    :param keep_ratio: 最近多少比例的预算保留原文。
    :param timeout: 摘要超时；``None`` 时读 ``context_summary_timeout``。
    :param summarizer: 注入摘要器（用例用）；缺省走 ``summary`` 使用点。
    :return: 压缩后的历史；任何失败都退化为省略标记，不会抛异常。
    """
    items = [str(message) for message in messages if str(message).strip()]
    if not items:
        return []

    if budget_tokens is None:
        from ...config import config

        budget_tokens = int(
            config.get("context_budget_tokens", DEFAULT_BUDGET_TOKENS)
            or DEFAULT_BUDGET_TOKENS
        )
    if budget_tokens <= 0:
        return items

    if estimate_messages(items) <= budget_tokens:
        return items

    if timeout is None:
        from ...config import config

        timeout = float(
            config.get("context_summary_timeout", DEFAULT_SUMMARY_TIMEOUT)
            or DEFAULT_SUMMARY_TIMEOUT
        )
    timeout = max(0.1, float(timeout))

    keep_tokens = max(1, int(budget_tokens * max(0.0, keep_ratio)))
    older, recent = _split_recent(items, keep_tokens)
    if not older:
        # 单条消息就超预算：截尾保最新，继续往下走没有可摘要的部分。
        return [_fit_tail(recent[-1], budget_tokens - 1)]

    older_text = "\n".join(older)
    prompt = (
        "把下面较早的聊天记录压缩成一段摘要，保留谁在什么时候说了什么、"
        "发生了什么以及结论。不要逐条复述，不要编造记录里没有的信息。\n"
        f"聊天记录：\n{older_text}"
    )
    cache_key = hashlib.sha256(older_text.encode("utf-8")).hexdigest()

    summary = ""
    try:
        if summarizer is None:
            summary = await _summarize(prompt, timeout, cache_key)
        else:
            summary = await asyncio.wait_for(summarizer(prompt), timeout=timeout)
        summary = str(summary or "").strip()
    except Exception as exc:
        log.debug(f"上下文摘要失败，退化为省略标记：{exc}")

    recent_tokens = estimate_messages(recent)
    if summary:
        marker = f"[更早 {len(older)} 条消息的摘要]"
        room = budget_tokens - recent_tokens - estimate_text_tokens(marker) - 1
        summary = _fit_head(summary, room) if room > 4 else ""
        if summary:
            first = f"{marker} {summary}"
        else:
            first = f"[更早 {len(older)} 条消息已省略]"
    else:
        first = f"[更早 {len(older)} 条消息已省略]"

    return _enforce_budget([first, *recent], budget_tokens)
