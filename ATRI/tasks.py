from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from ATRI.log import log

TASK_KEEP = 50
"""已完成任务保留条数，超出后淘汰最旧的。"""

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"


@dataclass
class TaskRecord:
    id: str
    kind: str
    """任务类型，如 backup.create / store.install / system.update"""
    title: str
    status: str = STATUS_QUEUED
    stage: str = "排队中"
    detail: str = ""
    result: Any = None
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    @property
    def done(self) -> bool:
        return self.status in (STATUS_SUCCEEDED, STATUS_FAILED)

    @property
    def ok(self) -> bool:
        return self.status == STATUS_SUCCEEDED

    def to_dict(self) -> dict:
        data = asdict(self)
        end = self.finished_at or self.updated_at
        data["elapsed"] = round(max(0.0, end - self.created_at), 1)
        data["done"] = self.done
        data["ok"] = self.ok
        return data


_TASKS: dict[str, TaskRecord] = {}
_RUNNING: dict[str, asyncio.Task] = {}
"""持有 asyncio.Task 引用，防止任务执行到一半被垃圾回收。"""

TaskFactory = Callable[[str], Awaitable[Any]]


def submit(
    kind: str,
    title: str,
    factory: TaskFactory,
    *,
    stage: str = "排队中",
    detail: str = "",
) -> TaskRecord:
    """提交一个后台任务，立即返回任务记录（含 ``id``）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError as exc:
        raise RuntimeError("任务框架只能在运行中的事件循环里提交任务") from exc

    task_id = uuid.uuid4().hex[:12]
    while task_id in _TASKS:
        task_id = uuid.uuid4().hex[:12]

    record = TaskRecord(
        id=task_id,
        kind=kind,
        title=title,
        stage=stage,
        detail=detail,
    )
    _TASKS[task_id] = record
    task = loop.create_task(_run(task_id, factory))
    _RUNNING[task_id] = task
    return record


async def _run(task_id: str, factory: TaskFactory) -> None:
    record = _TASKS.get(task_id)
    if record is None:
        return
    record.status = STATUS_RUNNING
    record.started_at = time.time()
    record.updated_at = record.started_at
    record.stage = "执行中"
    try:
        result = await factory(task_id)
    except asyncio.CancelledError:
        record.status = STATUS_FAILED
        record.error = "任务已取消"
        record.detail = ""
        record.stage = "已取消"
        record.updated_at = time.time()
        record.finished_at = record.updated_at
        raise
    except Exception as exc:
        record.status = STATUS_FAILED
        record.error = str(exc) or type(exc).__name__
        record.stage = "失败"
        record.updated_at = time.time()
        record.finished_at = record.updated_at
        log.error(f"后台任务 {record.kind}（{record.id}）失败：{record.error}")
    else:
        record.status = STATUS_SUCCEEDED
        record.result = result
        record.stage = "已完成"
        record.updated_at = time.time()
        record.finished_at = record.updated_at
    finally:
        _RUNNING.pop(task_id, None)
        _trim()


def update(
    task_id: str,
    *,
    stage: str | None = None,
    detail: str | None = None,
) -> None:
    """更新任务的阶段或补充说明；已结束或不存在时忽略。"""
    record = _TASKS.get(task_id)
    if record is None or record.done:
        return
    if stage is not None:
        record.stage = stage
    if detail is not None:
        record.detail = detail
    record.updated_at = time.time()


def get(task_id: str) -> TaskRecord | None:
    return _TASKS.get(task_id)


def list_tasks(limit: int = 20) -> list[dict]:
    """最近的任务历史，新的在前；进行中的附带 ``done=False``。"""
    if limit <= 0:
        return []
    items = sorted(_TASKS.values(), key=lambda record: record.created_at, reverse=True)
    return [record.to_dict() for record in items[:limit]]


def active_count() -> int:
    return sum(1 for record in _TASKS.values() if not record.done)


async def wait(task_id: str, timeout: float | None = None) -> TaskRecord | None:
    """等待任务结束（测试与内部收尾用）。"""
    task = _RUNNING.get(task_id)
    if task is not None:
        if timeout is None:
            await asyncio.shield(task)
        else:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    return _TASKS.get(task_id)


def clear() -> None:
    """供测试重置。"""
    for task in _RUNNING.values():
        if not task.done():
            task.cancel()
    _RUNNING.clear()
    _TASKS.clear()


def _trim() -> None:
    finished = [record for record in _TASKS.values() if record.done]
    if len(finished) <= TASK_KEEP:
        return
    finished.sort(key=lambda record: record.finished_at or record.updated_at)
    for stale in finished[: len(finished) - TASK_KEEP]:
        _TASKS.pop(stale.id, None)
