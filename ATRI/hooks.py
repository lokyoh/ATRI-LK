from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nonebot.exception import IgnoredException

from ATRI import trace as atri_trace
from ATRI.log import get_plugin_logger, log

HOOK_MESSAGE_RECEIVED = "message.received"
HOOK_BEFORE_SEND = "message.before_send"
HOOK_CONFIG_CHANGED = "config.changed"

HOOK_NAMES = (
    HOOK_MESSAGE_RECEIVED,
    HOOK_BEFORE_SEND,
    HOOK_CONFIG_CHANGED,
)

DEFAULT_PRIORITY = 100
"""默认优先级；数值越小越先执行，同优先级按注册顺序。"""

_PENDING_TASKS: set[asyncio.Task] = set()


@dataclass
class IncomingContext:
    """消息到达前传给钩子的上下文。"""

    bot: Any
    event: Any
    state: Any
    trace_id: str = ""
    recorder: Any = field(default=None, repr=False)
    stopped: bool = False
    stop_reason: str = ""

    def stop(self, reason: str = "") -> None:
        """终止本次事件，不再进入后续钩子与 matcher。"""
        self.stopped = True
        self.stop_reason = str(reason or "")


@dataclass
class OutgoingContext:
    """发送前传给钩子的上下文。"""

    messages: list[str]
    target: str = ""
    source: str = ""
    trace_id: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    recorder: Any = field(default=None, repr=False)
    changed: bool = False
    cancelled: bool = False
    cancel_reason: str = ""

    def cancel(self, reason: str = "") -> None:
        """清空待发送内容并取消本次发送。"""
        self.messages = []
        self.cancelled = True
        self.cancel_reason = str(reason or "")


@dataclass
class ConfigChangeContext:
    """配置变更后传给钩子的上下文。"""

    service: str
    config: Any
    source: str
    changed: tuple[str, ...] = ()
    recorder: Any = field(default=None, repr=False)


@dataclass
class _Registration:
    hook: str
    func: Callable[..., Any]
    owner: str
    priority: int
    order: int


class HookHandle:
    """一次钩子注册的句柄；调用 ``unsubscribe()`` 或直接调用本对象可注销。"""

    def __init__(self, registry: HookRegistry, registration: _Registration):
        self._registry = registry
        self._registration = registration

    @property
    def hook(self) -> str:
        return self._registration.hook

    @property
    def owner(self) -> str:
        return self._registration.owner

    @property
    def func(self) -> Callable[..., Any]:
        return self._registration.func

    def unsubscribe(self) -> None:
        self._registry._remove(self._registration)

    def __call__(self) -> None:
        self.unsubscribe()


def _log_error(
    owner: str,
    action: str,
    exc: BaseException | None = None,
    recorder: Any = None,
) -> None:
    message = f"{action}（{owner or '全局'}）"
    if exc is not None:
        message = f"{message}：{type(exc).__name__}: {exc}"
    logger = get_plugin_logger(owner) if owner else log
    if exc is not None:
        logger.opt(exception=exc).warning(message)
    else:
        logger.warning(message)
    trace_note(recorder, action, detail=message, owner=owner)


def trace_note(
    recorder: Any,
    action: str,
    *,
    detail: str = "",
    owner: str = "",
    **extra: Any,
) -> None:
    """把钩子动作写入当前 trace；没有 trace 时静默跳过。"""
    if recorder is None:
        recorder = atri_trace.current()
    if recorder is None:
        return
    with contextlib.suppress(Exception):
        recorder.note("hook", action, detail=detail, owner=owner, **extra)


def _iter_registrations(hook: str) -> list[_Registration]:
    return list(hooks._hooks.get(hook, []))


class HookRegistry:
    """固定钩子点的注册表。"""

    def __init__(self) -> None:
        self._hooks: dict[str, list[_Registration]] = {name: [] for name in HOOK_NAMES}
        self._order = 0

    def register(
        self,
        hook: str,
        func: Callable[..., Any],
        *,
        owner: str = "",
        priority: int = DEFAULT_PRIORITY,
    ) -> HookHandle:
        """注册一个钩子；返回可注销的句柄。

        同一 ``(hook, owner, func)`` 重复注册只保留第一次注册，直接返回已有句柄。
        """
        if hook not in self._hooks:
            raise ValueError(f"未知钩子：{hook}")
        if not callable(func):
            raise TypeError("钩子必须是可调用对象")
        try:
            priority = int(priority)
        except (TypeError, ValueError) as exc:
            raise ValueError("钩子优先级必须是整数") from exc
        for item in self._hooks[hook]:
            if item.owner == owner and item.func == func:
                return HookHandle(self, item)
        self._order += 1
        registration = _Registration(
            hook=hook,
            func=func,
            owner=str(owner or ""),
            priority=priority,
            order=self._order,
        )
        self._hooks[hook].append(registration)
        self._hooks[hook].sort(key=lambda item: (item.priority, item.order))
        return HookHandle(self, registration)

    def unhook(
        self,
        hook: str,
        func: Callable[..., Any],
        *,
        owner: str | None = None,
    ) -> int:
        """注销匹配的钩子，返回移除的条目数。"""
        if hook not in self._hooks:
            raise ValueError(f"未知钩子：{hook}")
        removed = 0
        for item in list(self._hooks[hook]):
            if item.func == func and (owner is None or item.owner == owner):
                self._remove(item)
                removed += 1
        return removed

    def clear_owner(self, owner: str) -> int:
        """清空某个归属（服务名）的所有钩子，返回移除数量。"""
        removed = 0
        for items in self._hooks.values():
            for item in list(items):
                if item.owner == owner:
                    self._remove(item)
                    removed += 1
        return removed

    def clear(self) -> None:
        """清空所有钩子（测试与重置用）。"""
        for items in self._hooks.values():
            items.clear()

    def registrations(self, hook: str) -> tuple[_Registration, ...]:
        if hook not in self._hooks:
            raise ValueError(f"未知钩子：{hook}")
        return tuple(self._hooks[hook])

    def _remove(self, registration: _Registration) -> None:
        items = self._hooks.get(registration.hook)
        if not items:
            return
        try:
            items.remove(registration)
        except ValueError:
            return


hooks = HookRegistry()


def register(
    hook: str,
    func: Callable[..., Any],
    *,
    owner: str = "",
    priority: int = DEFAULT_PRIORITY,
) -> HookHandle:
    return hooks.register(hook, func, owner=owner, priority=priority)


def unhook(
    hook: str,
    func: Callable[..., Any],
    *,
    owner: str | None = None,
) -> int:
    return hooks.unhook(hook, func, owner=owner)


def clear_owner(owner: str) -> int:
    return hooks.clear_owner(owner)


async def _call(reg: _Registration, ctx: Any) -> Any:
    result = reg.func(ctx)
    if inspect.isawaitable(result):
        result = await result
    return result


async def dispatch_incoming(ctx: IncomingContext) -> bool:
    """依次执行消息到达钩子；返回是否继续处理本次事件。"""
    for reg in _iter_registrations(HOOK_MESSAGE_RECEIVED):
        try:
            result = await _call(reg, ctx)
        except IgnoredException as exc:
            ctx.stop(str(exc))
            break
        except Exception as exc:
            _log_error(
                reg.owner,
                f"钩子 {HOOK_MESSAGE_RECEIVED} 执行失败",
                exc,
                ctx.recorder,
            )
            continue
        if result is False:
            ctx.stop()
        if ctx.stopped:
            break
    if ctx.stopped:
        trace_note(
            ctx.recorder,
            "message.received",
            detail=ctx.stop_reason or "事件被插件钩子终止",
        )
    return not ctx.stopped


async def dispatch_before_send(ctx: OutgoingContext) -> list[str]:
    """依次执行发送前钩子，返回最终要发送的文本块列表。"""
    for reg in _iter_registrations(HOOK_BEFORE_SEND):
        before = list(ctx.messages)
        try:
            result = await _call(reg, ctx)
        except Exception as exc:
            _log_error(
                reg.owner,
                f"钩子 {HOOK_BEFORE_SEND} 执行失败",
                exc,
                ctx.recorder,
            )
            continue
        if result is None:
            updated = list(ctx.messages)
        elif isinstance(result, str):
            updated = [result] if result.strip() else []
        elif isinstance(result, list | tuple):
            updated = [str(item) for item in result if str(item or "").strip()]
        else:
            _log_error(
                reg.owner,
                f"钩子 {HOOK_BEFORE_SEND} 返回值类型不支持",
                None,
                ctx.recorder,
            )
            continue
        updated = [str(item) for item in updated if str(item or "").strip()]
        ctx.messages = updated
        if updated == before:
            continue
        ctx.changed = True
        if not updated:
            ctx.cancel()
            trace_note(
                ctx.recorder,
                "message.before_send",
                detail="发送内容被插件钩子取消",
                owner=reg.owner,
            )
            break
        trace_note(
            ctx.recorder,
            "message.before_send",
            detail="发送内容被插件钩子修改",
            owner=reg.owner,
        )
    if not ctx.messages:
        ctx.cancelled = True
    return list(ctx.messages)


def notify_config_changed(ctx: ConfigChangeContext) -> None:
    """派发配置变更钩子；同步钩子立即执行，异步钩子投递到运行中的事件循环。"""
    for reg in _iter_registrations(HOOK_CONFIG_CHANGED):
        try:
            result = reg.func(ctx)
        except Exception as exc:
            _log_error(
                reg.owner,
                f"钩子 {HOOK_CONFIG_CHANGED} 执行失败",
                exc,
                ctx.recorder,
            )
            continue
        if inspect.isawaitable(result):
            _schedule_coroutine(
                result,
                owner=reg.owner,
                action=f"钩子 {HOOK_CONFIG_CHANGED} 执行失败",
                recorder=ctx.recorder,
            )


def _schedule_coroutine(
    coro: Any,
    *,
    owner: str,
    action: str,
    recorder: Any = None,
) -> bool:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        with contextlib.suppress(Exception):
            coro.close()
        _log_error(owner, f"{action}：没有运行中的事件循环，已跳过", None, recorder)
        return False

    async def _runner() -> Any:
        try:
            return await coro
        except Exception as exc:
            _log_error(owner, action, exc, recorder)
            return None

    task = loop.create_task(_runner())
    _PENDING_TASKS.add(task)
    task.add_done_callback(_PENDING_TASKS.discard)
    return True


async def run_callback(
    func: Callable[..., Any],
    *,
    owner: str = "",
    label: str = "",
    recorder: Any = None,
) -> Any:
    """执行同步/异步生命周期回调，异常只记录不抛出。"""
    try:
        result = func()
        if inspect.isawaitable(result):
            result = await result
        return result
    except Exception as exc:
        _log_error(owner, f"{label or '回调'}执行失败", exc, recorder)
        return None


def invoke_now(
    func: Callable[..., Any],
    *,
    owner: str = "",
    label: str = "",
    recorder: Any = None,
) -> None:
    """立即调用回调；同步函数直接执行，异步结果投递到当前循环或新开循环。"""
    try:
        result = func()
    except Exception as exc:
        _log_error(owner, f"{label or '回调'}执行失败", exc, recorder)
        return
    if not inspect.isawaitable(result):
        return

    async def _runner() -> Any:
        try:
            return await result
        except Exception as exc:
            _log_error(owner, f"{label or '回调'}执行失败", exc, recorder)
            return None

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(_runner())
        except Exception as exc:
            _log_error(owner, f"{label or '回调'}执行失败", exc, recorder)
        return

    task = loop.create_task(_runner())
    _PENDING_TASKS.add(task)
    task.add_done_callback(_PENDING_TASKS.discard)
