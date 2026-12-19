from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager

_chat_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "atri_llm_chat_id", default=""
)
_user_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "atri_llm_user_id", default=""
)


def current() -> tuple[str, str]:
    """当前绑定的 ``(chat_id, user_id)``；没有绑定时是空串对。"""
    return _chat_id.get(), _user_id.get()


@contextmanager
def bind(chat_id: str = "", user_id: str = "") -> Iterator[None]:
    """在 ``with`` 内绑定用量归属；退出时恢复原值。"""
    chat_token = _chat_id.set(str(chat_id or ""))
    user_token = _user_id.set(str(user_id or ""))
    try:
        yield
    finally:
        _chat_id.reset(chat_token)
        _user_id.reset(user_token)
