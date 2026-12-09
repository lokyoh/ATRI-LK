import asyncio
import random
from enum import Enum

import httpx

MAX_ATTEMPTS = 3
"""含首次在内的总尝试次数"""

BACKOFF_SECONDS = (0.5, 1.5)
"""第 1、2 次重试前的基准等待"""

_JITTER = 0.25
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429})


class Kind(Enum):
    RETRYABLE = "可重试"
    AUTH = "鉴权失败"
    FATAL = "不可重试"


def classify(exc: Exception) -> Kind:
    if isinstance(exc, httpx.TransportError):
        return Kind.RETRYABLE
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        return Kind.FATAL
    if status in _RETRYABLE_STATUS or status >= 500:
        return Kind.RETRYABLE
    if status in (401, 403):
        return Kind.AUTH
    return Kind.FATAL


def backoff_delay(attempt: int, rng: random.Random | None = None) -> float:
    base = BACKOFF_SECONDS[min(max(attempt, 1), len(BACKOFF_SECONDS)) - 1]
    return max(0.0, base * (1 + (rng or random).uniform(-_JITTER, _JITTER)))


def describe(exc: Exception) -> str:
    text = str(exc).replace("\n", " ").strip()[:200]
    status = getattr(exc, "status_code", None)
    head = f"{type(exc).__name__}({status})" if status else type(exc).__name__
    return f"{head}: {text}" if text else head


async def call_with_retry(func):
    """只在可重试错误上退避，最后一次失败原样抛出。"""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return await func()
        except Exception as exc:
            if attempt == MAX_ATTEMPTS or classify(exc) is not Kind.RETRYABLE:
                raise
            await asyncio.sleep(backoff_delay(attempt))
