import re

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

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


__all__ = ["router"]
