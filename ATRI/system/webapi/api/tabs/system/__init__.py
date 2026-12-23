import math
import re

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ATRI.auth.trace import trace_buffer
from ATRI.exceptions import (
    ErrorInfo,
    cleanup_errors,
    list_errors,
    load_error,
    str_traceback,
)
from ATRI.log import log
from ATRI.selfcheck import run_checks

from ....base_model import Result, SystemFolderSize
from ....security import authentication
from ....utils import get_system_disk, validate_path

router = APIRouter(prefix="/system")

_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class CleanupErrorsParam(BaseModel):
    keep_days: int = 30
    """保留天数，超过该天数的错误文件会被清理"""


@router.get(
    "/errors",
    dependencies=[authentication()],
    response_model=Result[list[ErrorInfo]],
    response_class=JSONResponse,
    description="列出最近的错误记录（按时间倒序）",
)
async def _(limit: int = Query(50, ge=1, le=500)) -> Result[list[ErrorInfo]]:
    try:
        return Result.ok(list_errors(limit), "拿到错误列表啦!")
    except Exception as e:
        log.error(f"{router.prefix}/errors 调用错误:{str_traceback(e)}")
        return Result.fail(f"获取错误列表失败：{type(e).__name__}: {e}")


@router.get(
    "/error_detail",
    dependencies=[authentication()],
    response_model=Result[ErrorInfo],
    response_class=JSONResponse,
    description="按追踪号读取单条错误详情",
)
async def _(track_id: str) -> Result[ErrorInfo]:
    if not _TRACK_ID_RE.match(track_id):
        return Result.fail("追踪号不合法", 400)
    try:
        info = load_error(track_id)
        return Result.ok(info, "拿到错误详情啦!")
    except OSError:
        return Result.fail(f"未找到追踪号 {track_id}", 404)
    except Exception as e:
        log.error(f"{router.prefix}/error_detail 调用错误:{str_traceback(e)}")
        return Result.fail(f"读取错误详情失败：{type(e).__name__}: {e}")


@router.post(
    "/cleanup_errors",
    dependencies=[authentication()],
    response_model=Result[dict],
    response_class=JSONResponse,
    description="清理超过保留期的错误归档文件",
)
async def _(param: CleanupErrorsParam | None = None) -> Result[dict]:
    keep_days = param.keep_days if param is not None else 30
    if keep_days <= 0:
        return Result.fail("keep_days 必须大于 0", 400)
    try:
        removed = cleanup_errors(keep_days)
        return Result.ok(
            {"removed": removed, "keep_days": keep_days}, f"已清理 {removed} 条错误"
        )
    except Exception as e:
        log.error(f"{router.prefix}/cleanup_errors 调用错误:{str_traceback(e)}")
        return Result.fail(f"清理错误归档失败：{type(e).__name__}: {e}")


@router.get(
    "/selfcheck",
    dependencies=[authentication()],
    response_model=Result[list[dict]],
    response_class=JSONResponse,
    description="运行系统自检并返回各项结果",
)
async def _() -> Result[list[dict]]:
    try:
        results = await run_checks()
        data = [
            {
                "name": item.name,
                "ok": item.ok,
                "detail": item.detail,
                "hint": item.hint,
                "skipped": item.skipped,
            }
            for item in results
        ]
        return Result.ok(data, "自检完成")
    except Exception as e:
        log.error(f"{router.prefix}/selfcheck 调用错误:{str_traceback(e)}")
        return Result.fail(f"运行自检失败：{type(e).__name__}: {e}")


@router.get(
    "/folder_sizes",
    dependencies=[authentication()],
    response_model=Result[list[SystemFolderSize]],
    response_class=JSONResponse,
    description="按目录统计项目内的磁盘占用（路径限制在项目根目录内）",
)
async def _(path: str | None = None) -> Result[list[SystemFolderSize]]:
    target, error = validate_path(path)
    if target is None:
        return Result.fail(error or "路径不合法", 400)
    if not target.exists():
        return Result.fail(f"路径不存在：{path}", 404)
    if not target.is_dir():
        return Result.fail(f"不是目录：{path}", 400)
    try:
        sizes = await get_system_disk(str(target))
        return Result.ok(sizes, "拿到磁盘占用啦!")
    except Exception as e:
        log.error(f"{router.prefix}/folder_sizes 调用错误:{str_traceback(e)}")
        return Result.fail(f"统计磁盘占用失败：{type(e).__name__}: {e}")


def _summarize_traces(traces) -> list[dict]:
    grouped: dict[str, list] = {}
    for trace in traces:
        key = trace.service or "(无服务)"
        grouped.setdefault(key, []).append(trace)
    summaries = []
    for service, group in grouped.items():
        durations = sorted(float(t.duration_ms or 0.0) for t in group)
        p95_index = max(0, math.ceil(len(durations) * 0.95) - 1)
        total_ms = sum(durations)
        summaries.append(
            {
                "service": service,
                "count": len(group),
                "deny": sum(1 for t in group if t.decision == "deny"),
                "avg_ms": round(total_ms / len(group), 3),
                "p95_ms": round(durations[p95_index], 3),
                "max_ms": round(durations[-1], 3),
            }
        )
    summaries.sort(key=lambda item: (-item["p95_ms"], -item["count"], item["service"]))
    return summaries


@router.get(
    "/auth_traces",
    dependencies=[authentication()],
    response_model=Result[dict],
    response_class=JSONResponse,
    description="获取鉴权追踪与按服务聚合的 P95 耗时（按 P95 降序）",
)
async def _(
    service: str | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> Result[dict]:
    try:
        items = trace_buffer.recent(trace_buffer.capacity)
        if service:
            items = [item for item in items if (item.service or "(无服务)") == service]
        summaries = _summarize_traces(items)
        recent = list(reversed(items))[:limit]
        return Result.ok(
            {
                "total": len(items),
                "capacity": trace_buffer.capacity,
                "services": summaries,
                "traces": [
                    {
                        "trace_id": item.trace_id,
                        "created_at": item.created_at,
                        "decision": item.decision,
                        "stage": item.stage,
                        "reason": item.reason,
                        "service": item.service,
                        "bot_id": item.bot_id,
                        "user_id": item.user_id,
                        "group_id": item.group_id,
                        "duration_ms": item.duration_ms,
                    }
                    for item in recent
                ],
            },
            "拿到鉴权追踪啦!",
        )
    except Exception as e:
        log.error(f"{router.prefix}/auth_traces 调用错误:{str_traceback(e)}")
        return Result.fail(f"读取鉴权追踪失败：{type(e).__name__}: {e}")


__all__ = ["router"]
