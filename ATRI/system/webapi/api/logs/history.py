import re

from fastapi import APIRouter, Query
from nonebot.utils import run_sync

from ATRI.dir import DATA_DIR

from ...base_model import Result, normalize_page, paginate
from ...security import authentication

router = APIRouter(prefix="/logs")

LOGGER_DIR = DATA_DIR / "logs"
LOG_TYPES = ("info", "warning", "error", "debug")
"""日志文件按级别分目录存放，与 ATRI.log 的 sink 配置一致"""
_LOG_NAME_PATTERN = re.compile(r"^[\w.\-]+\.log$")
"""文件名白名单：只允许单层文件名，杜绝路径拼接注入。

loguru 轮转会把它改名成 ``20261125-23.2026-11-25_23-28-10_756995.log``，
只认 ``YYYYMMDD-HH.log`` 会让越过 10MB 的旧日志整份消失。
"""


def _valid_log_name(name: str) -> bool:
    return bool(_LOG_NAME_PATTERN.match(name)) and ".." not in name


@router.get(
    "/files",
    dependencies=[authentication()],
    description="列出可检索的历史日志文件（可选 index/size 分页）",
)
async def list_log_files(
    index: int | None = None, size: int | None = None
) -> Result[list[dict] | dict]:
    try:
        normalize_page(index, size)
    except ValueError as e:
        return Result.fail(str(e), 400)
    files: list[dict] = []
    for log_type in LOG_TYPES:
        folder = LOGGER_DIR / log_type
        if not folder.is_dir():
            continue
        for log_file in folder.glob("*.log"):
            if not _valid_log_name(log_file.name):
                continue
            try:
                file_size = log_file.stat().st_size
            except OSError:
                # 正好撞上 loguru 轮转改名，这一份下一轮再列
                continue
            files.append({"type": log_type, "name": log_file.name, "size": file_size})
    files.sort(key=lambda item: (item["type"], item["name"]))
    return Result.ok(paginate(files, index, size))


def _read_and_filter(path, keyword: str) -> list[str]:
    """整读 + 过滤，放线程池执行：10MB 文件约百毫秒级，同步跑会阻塞事件循环"""
    # 单文件 rotation 上限 10MB，整读可接受；坏字节用替换符兜底
    with path.open(encoding="utf8", errors="replace") as f:
        lines = [line.rstrip("\r\n") for line in f]
    lines = [line for line in lines if line.strip()]
    if keyword:
        kw = keyword.lower()
        lines = [line for line in lines if kw in line.lower()]
    return lines


@router.get(
    "/history",
    dependencies=[authentication()],
    description="检索历史日志文件（关键字过滤 + 服务端分页）",
)
async def query_history(
    log_type: str = Query(default="info", alias="type"),
    name: str = Query(...),
    page: int | None = None,
    index: int | None = None,
    size: int = 500,
    keyword: str = "",
) -> Result[dict]:
    if log_type not in LOG_TYPES:
        return Result.fail("无效的日志类型")
    if not _valid_log_name(name):
        return Result.fail("无效的日志文件名")
    current = 1 if page is None else page
    if index is not None:
        current = index
    if current < 1:
        return Result.fail("页码 index 不能小于 1", 400)
    if size < 1 or size > 2000:
        return Result.fail("每页数量 size 需在 1 到 2000 之间", 400)
    path = LOGGER_DIR / log_type / name
    if not path.is_file():
        return Result.fail("日志文件不存在")

    lines = await run_sync(_read_and_filter)(path, keyword)

    total = len(lines)
    start = (current - 1) * size
    return Result.ok(
        {
            "total": total,
            "page": current,
            "index": current,
            "size": size,
            "lines": lines[start : start + size],
        }
    )
