from pathlib import Path

from ATRI.event import Priority, daily_update
from ATRI.log import log

IMAGE_CLEANUP_TIME = 30 * 24 * 60 * 60


@daily_update(priority=Priority.LOW)
async def agent_daily_task():
    from .memory.manage import (
        backfill_vectors,
        consolidate_memories,
        summarize_memories,
    )

    await summarize_memories()
    # 归并放在总结之后、补算之前：先压掉旧的，再给剩下的补向量，
    # 免得给即将退出检索的原记忆白算一次嵌入。
    await consolidate_memories()
    await backfill_vectors()


def _cleanup_chat_files(path: Path, days: int = 30) -> int:
    """删掉过期的聊天历史 json，以及按 mtime 判期的 md 正文与工具全文 txt。

    两类文件命名不同，判期方式也不同：历史是 `<date>.json`，
    md / txt 是 `<时间戳>`。旧逻辑只用 `fromisoformat` 判所有文件，
    其余一律抛 ValueError 被跳过，于是永久累积。
    """
    from datetime import date, timedelta

    from ATRI.utils.datetime import now, today

    history_cutoff = today() - timedelta(days=days)
    md_cutoff = (now() - timedelta(days=days)).timestamp()
    removed = 0
    for file_path in path.rglob("*"):
        if not file_path.is_file():
            continue
        if file_path.suffix in {".md", ".txt"}:
            try:
                if file_path.stat().st_mtime < md_cutoff:
                    file_path.unlink()
                    removed += 1
            except OSError:
                continue
            continue
        try:
            file_date = date.fromisoformat(file_path.stem)
        except ValueError:
            continue
        if file_date < history_cutoff:
            file_path.unlink()
            removed += 1
    return removed


@daily_update(priority=Priority.NORMAL)
async def agent_cleanup_task():
    log.info("执行 Agent 清理任务")
    from .telemetry import prune_old_files

    prune_old_files()

    from ATRI.utils.datetime import now, now_timestamp
    from ATRI.utils.sqlite import DataBase

    from ..service import plugin

    cutoff = now_timestamp() - IMAGE_CLEANUP_TIME
    deleted_rows = (
        DataBase("atri.db").get_exist_table("IMAGE").delete(f"UPDATE_AT < {cutoff}")
    )
    if deleted_rows > 0:
        log.info(f"清理了 {deleted_rows} 个图片缓存记录")

    removed_files = _cleanup_chat_files(plugin.get_path() / "chat")
    if removed_files > 0:
        log.info(f"清理了 {removed_files} 个聊天历史文件")

    # 服务消息流水是旁路记录，同样按天分文件、同样要清。
    removed_notices = _cleanup_chat_files(plugin.get_path() / "notice")
    if removed_notices > 0:
        log.info(f"清理了 {removed_notices} 个服务消息文件")

    from ATRI.exceptions import cleanup_errors

    removed_errors = cleanup_errors(30)
    if removed_errors > 0:
        log.info(f"清理了 {removed_errors} 个过期错误记录")

    current_time = now()
    target_year = current_time.year - 2
    start_of_year = current_time.replace(
        year=target_year, month=1, day=1, hour=0, minute=0, second=0, microsecond=0
    )
    start_of_next_year = start_of_year.replace(year=target_year + 1)
    usage_db = DataBase("agent.db")
    try:
        deleted_usage_rows = usage_db.get_exist_table("tokens").delete(
            "created_at >= "
            f"{start_of_year.timestamp()} AND created_at < {start_of_next_year.timestamp()}"
        )
    finally:
        usage_db.disconnect()
    if deleted_usage_rows > 0:
        log.info(f"已删除 {target_year} 年模型 Token 使用记录：{deleted_usage_rows} 条")


def init():
    from .life import get_life_system

    try:
        get_life_system().ensure()
    except Exception as exc:
        log.warning(f"生活数据初始化失败：{exc}")
