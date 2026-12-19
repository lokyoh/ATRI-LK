from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ATRI import tasks as task_manager
from ATRI.log import log

from ..base_model import Result
from ..security import authentication

router = APIRouter(prefix="/tasks")


class TaskSubmitted(BaseModel):
    task_id: str
    """任务号，用于轮询 /tasks/{task_id}"""
    kind: str
    title: str
    status: str


@router.get(
    "/list",
    dependencies=[authentication()],
    response_model=Result[list[dict]],
    response_class=JSONResponse,
    description="列出最近的后台任务（按创建时间倒序）",
)
async def _(
    limit: int = Query(20, ge=1, le=100),
    done_only: bool = Query(False),
) -> Result[list[dict]]:
    try:
        items = task_manager.list_tasks(limit=100)
        if done_only:
            items = [item for item in items if item.get("done")]
        return Result.ok(items[:limit], "拿到任务列表啦!")
    except Exception as e:
        log.error(f"{router.prefix}/list 调用错误:{e}")
        return Result.fail(f"获取任务列表失败：{type(e).__name__}: {e}")


@router.get(
    "/history",
    dependencies=[authentication()],
    response_model=Result[list[dict]],
    response_class=JSONResponse,
    description="后台任务历史（/list 的别名）",
)
async def _(
    limit: int = Query(20, ge=1, le=100),
    done_only: bool = Query(False),
) -> Result[list[dict]]:
    items = task_manager.list_tasks(limit=100)
    if done_only:
        items = [item for item in items if item.get("done")]
    return Result.ok(items[:limit], "拿到任务历史啦!")


@router.get(
    "/{task_id}",
    dependencies=[authentication()],
    response_model=Result[dict],
    response_class=JSONResponse,
    description="查询单个后台任务的状态与结果",
)
async def _(task_id: str) -> Result[dict]:
    record = task_manager.get(task_id)
    if record is None:
        return Result.fail(f"任务不存在：{task_id}", 404)
    return Result.ok(record.to_dict(), "拿到任务状态啦!")


__all__ = ["TaskSubmitted", "router"]
