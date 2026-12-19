from __future__ import annotations

import contextvars
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any

#: 事件 state 里保存 recorder 的键。auth preprocessor 写、handler 读。
STATE_KEY = "atri_trace"

_current: contextvars.ContextVar[TraceRecorder | None] = contextvars.ContextVar(
    "atri_trace", default=None
)


@dataclass
class Span:
    """一段可观测的耗时。"""

    name: str
    duration_ms: float
    ok: bool = True
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "duration_ms": self.duration_ms,
            "ok": self.ok,
        }
        if self.detail:
            payload["detail"] = self.detail
        return payload


class TraceRecorder:
    """一条消息的追踪记录器。"""

    def __init__(
        self,
        trace_id: str | None = None,
        service: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.trace_id = trace_id or uuid.uuid4().hex[:12]
        self.service = str(service or "")
        self.started_at = time.perf_counter()
        self.spans: list[Span] = []
        self.notes: list[dict[str, str]] = []
        self.meta: dict[str, Any] = dict(meta or {})
        self._finished = False

    @property
    def duration_ms(self) -> float:
        return (time.perf_counter() - self.started_at) * 1000

    def add_span(
        self, name: str, duration_ms: float, *, ok: bool = True, detail: str = ""
    ) -> Span:
        span = Span(
            name=str(name),
            duration_ms=round(float(duration_ms), 3),
            ok=bool(ok),
            detail=str(detail or ""),
        )
        self.spans.append(span)
        return span

    @contextmanager
    def span(self, name: str, *, ok: bool = True, detail: str = "") -> Iterator[None]:
        """包住一段代码，无论成功失败都记下耗时。"""
        started = time.perf_counter()
        try:
            yield
        except BaseException:
            self.add_span(
                name,
                (time.perf_counter() - started) * 1000,
                ok=False,
                detail=detail or "exception",
            )
            raise
        else:
            self.add_span(
                name, (time.perf_counter() - started) * 1000, ok=ok, detail=detail
            )

    def note(self, kind: str, action: str, *, detail: str = "", **extra: Any) -> None:
        """记一条「发生了什么」；不参与耗时统计，只给排查用。"""
        if len(self.notes) >= 50:
            return
        item = {"kind": str(kind), "action": str(action)}
        if detail:
            item["detail"] = str(detail)
        item.update({key: str(value) for key, value in extra.items() if value})
        self.notes.append(item)

    def snapshot(self, outcome: str = "ok") -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "service": self.service or None,
            "duration_ms": round(self.duration_ms, 3),
            "spans": [span.as_dict() for span in self.spans],
            "notes": list(self.notes),
            "outcome": str(outcome or "ok"),
            **self.meta,
        }

    def finish(self, outcome: str = "ok") -> dict[str, Any]:
        """写一条汇总埋点；重复调用只有第一次生效。"""
        if self._finished:
            return {}
        self._finished = True
        payload = self.snapshot(outcome)
        try:
            from ATRI.system.agent.agent.telemetry import telemetry

            telemetry.record("trace", **payload)
        except Exception:
            pass
        return payload


# ------------------------------------------------------------ contextvar


def current() -> TraceRecorder | None:
    """当前任务绑定的记录器；没有则为 ``None``。"""
    return _current.get()


def current_id() -> str:
    """当前 trace_id；没有绑定时返回空串。"""
    recorder = current()
    return recorder.trace_id if recorder is not None else ""


def bind(recorder: TraceRecorder | None):
    """绑定记录器，返回可用于恢复的 token。"""
    return _current.set(recorder)


def unbind(token) -> None:
    with suppress(ValueError, RuntimeError):
        _current.reset(token)


@contextmanager
def use(recorder: TraceRecorder | None):
    """在 ``with`` 内绑定记录器；``None`` 时什么也不做。"""
    if recorder is None:
        yield None
        return
    token = _current.set(recorder)
    try:
        yield recorder
    finally:
        with suppress(ValueError, RuntimeError):
            _current.reset(token)


def new(service: str = "", trace_id: str | None = None, **meta: Any) -> TraceRecorder:
    return TraceRecorder(trace_id=trace_id, service=service, meta=meta)


# ------------------------------------------------------------ state 辅助


def from_state(state: Any, *, service: str = "") -> TraceRecorder:
    """从事件 state 取记录器；没有就新建并写回。

    NoneBot 的 preprocessor 跑在独立任务里，contextvar 不会回传给 handler，
    所以唯一可靠的传递媒介是共享的 ``state``。
    """
    if state is not None:
        existing = state.get(STATE_KEY)
        if isinstance(existing, TraceRecorder):
            if service and not existing.service:
                existing.service = str(service)
            return existing
    recorder = new(service)
    if state is not None:
        with suppress(Exception):
            state[STATE_KEY] = recorder
    return recorder


def finish_state(state: Any, outcome: str = "ok") -> dict[str, Any]:
    """事件结束：取出记录器并写汇总。"""
    if state is None:
        return {}
    recorder = state.pop(STATE_KEY, None)
    if not isinstance(recorder, TraceRecorder):
        return {}
    return recorder.finish(outcome)
