from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ATRI.log import log

#: 单个数据文件的目标大小上限（字节）。超过就换新文件。
#: 1MB ≈ 数千条事件，够分析一周的量而不至于让磁盘无感膨胀。
MAX_FILE_BYTES = 1 * 1024 * 1024

#: 保留多少天的数据文件。超期的最早在日任务里清掉。
RETENTION_DAYS = 14

#: 正文预览的截断长度
PREVIEW_CHARS = 120


def _telemetry_dir() -> Path:
    from ..service import plugin

    path = plugin.get_path() / "telemetry"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _current_trace_id() -> str:
    """当前消息的 trace_id；没有绑定时为空串。"""
    try:
        from ATRI import trace

        return trace.current_id()
    except Exception:
        return ""


class Telemetry:
    """采集器。

    **绝不抛异常**：埋点失败必须静默——它是旁路观测，
    不能因为磁盘满或权限问题把正常对话搞挂。
    """

    def __init__(self) -> None:
        self.enabled = True
        self.include_content = False
        self._lock = threading.Lock()

    def configure(self, enabled: bool, include_content: bool) -> None:
        self.enabled = bool(enabled)
        self.include_content = bool(include_content)

    def _current_file(self, root: Path) -> Path:
        day = datetime.now().strftime("%Y-%m-%d")
        candidate = root / f"{day}.jsonl"
        if candidate.exists() and candidate.stat().st_size >= MAX_FILE_BYTES:
            index = 1
            while True:
                rolled = root / f"{day}.{index}.jsonl"
                if not rolled.exists():
                    return rolled
                if rolled.stat().st_size < MAX_FILE_BYTES:
                    return rolled
                index += 1
        return candidate

    def record(self, event: str, **fields: Any) -> None:
        """写一条事件。任何异常都在这里吞掉。"""
        if not self.enabled:
            return
        try:
            payload: dict[str, Any] = {
                "ts": round(time.time(), 3),
                "event": str(event),
            }
            payload.update({k: v for k, v in fields.items() if v is not None})
            if "trace_id" not in payload:
                trace_id = _current_trace_id()
                if trace_id:
                    payload["trace_id"] = trace_id
            line = json.dumps(payload, ensure_ascii=False, default=str)
            root = _telemetry_dir()
            with self._lock:
                target = self._current_file(root)
                with open(target, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            self._fail_streak = 0
        except Exception as exc:
            self._fail_streak = getattr(self, "_fail_streak", 0) + 1
            if self._fail_streak == 1:
                log.warning(
                    f"埋点写入失败，行为数据将不会被记录：{exc}"
                    "（后续同类错误只记 debug）"
                )
            else:
                log.debug(f"埋点写入失败（第 {self._fail_streak} 次，忽略）：{exc}")

    def preview(self, text: Any) -> str | None:
        """按配置返回正文预览；未开启时返回 None。"""
        if not self.include_content or not text:
            return None
        body = str(text)
        return body[:PREVIEW_CHARS] + ("…" if len(body) > PREVIEW_CHARS else "")

    def turn(
        self,
        *,
        chat_id: str,
        rounds: int,
        duration: float,
        hit_limit: bool,
        failed: bool = False,
        proactive: bool = False,
        mode: str = "chat",
        skipped: bool = False,
    ) -> None:
        self.record(
            "turn",
            chat_id=chat_id,
            rounds=rounds,
            duration=round(duration, 3),
            hit_limit=hit_limit,
            failed=failed,
            proactive=proactive,
            mode=mode,
            skipped=skipped,
        )

    def tool(
        self,
        *,
        name: str,
        ok: bool,
        duration: float,
        error: str | None = None,
        legacy_name: str | None = None,
    ) -> None:
        self.record(
            "tool",
            name=name,
            legacy_name=legacy_name,
            ok=ok,
            duration=round(duration, 3),
            error=(str(error)[:200] if error else None),
        )

    def judge(
        self,
        *,
        chat_id: str,
        replied: bool,
        duration: float,
        reason: str | None = None,
        tag: str | None = None,
        parsed: bool | None = None,
        text: Any = None,
    ) -> None:
        self.record(
            "judge",
            chat_id=chat_id,
            replied=replied,
            duration=round(duration, 3),
            reason=reason,
            tag=tag,
            parsed=parsed,
            content_preview=self.preview(text),
        )

    def initiative(
        self, *, chat_id: str, allowed: bool, reason: str = "", kind: str = "reply"
    ) -> None:
        """记录一次「要不要说话」的判断。

        :param kind: ``reply`` = 有人说话时的插话判断（P2 限流）；
            ``start`` = 无人说话时主动开口的判断。
            **两者必须区分**：真实数据里 305 条 initiative 全部来自 reply，
            主动开口的拒绝（时段/冷却/冷群）一条都没记，
            导致「她为什么不主动开口」完全查不出来。
        """
        self.record(
            "initiative",
            chat_id=chat_id,
            allowed=allowed,
            reason=reason or None,
            kind=kind,
        )

    def feel(self, *, mood: float, irritation: float, source: str) -> None:
        self.record(
            "feel",
            mood=round(float(mood), 3),
            irritation=round(float(irritation), 3),
            source=source,
        )

    def decay(self, *, count: int, span_days: float) -> None:
        """一次遗忘结算。

        ``span_days`` 是本次结算覆盖的最长跨度：正常每天跑一次约等于 1.0，
        停机数日后恢复会明显偏大——这时才知道「补算了多少」，
        否则停机对遗忘的影响完全不可观测。
        """
        self.record("decay", count=count, span_days=span_days)

    def memory(
        self,
        *,
        queried: bool,
        hits: int,
        top_similarity: float | None = None,
        degraded: bool = False,
    ) -> None:
        self.record(
            "memory",
            queried=queried,
            hits=hits,
            top_similarity=(
                round(float(top_similarity), 3) if top_similarity is not None else None
            ),
            degraded=degraded,
        )

    def chat_render(
        self,
        *,
        kind: str,
        degraded: bool,
        seq: int = 0,
        chat_id: str = "",
        chars: int = 0,
        duration: float | None = None,
    ) -> None:
        """一次 Chat 表达渲染的结果。

        与 `tool` 分开：`tool` 记的是功能调用本身，这里记的是「表达」这一步；
        `degraded=True` 表示聊天模型缺失或失败，最终用 intent 兜底。
        """
        self.record(
            "chat_render",
            kind=kind,
            degraded=degraded,
            seq=seq,
            chat_id=chat_id,
            chars=chars,
            duration=round(float(duration), 3) if duration is not None else None,
        )

    def outbox(
        self,
        *,
        action: str,
        chat_id: str = "",
        pending: int = 0,
        sent: int = 0,
        reason: str = "",
    ) -> None:
        """队列观察点：满、超时、失败、排空。"""
        self.record(
            "outbox",
            action=action,
            chat_id=chat_id,
            pending=pending,
            sent=sent,
            reason=reason or None,
        )

    def life(
        self,
        *,
        action: str,
        ok: bool,
        duration: float | None = None,
        count: int = 0,
        detail: str = "",
        skipped: int = 0,
    ) -> None:
        """生活系统动作：``plan`` / ``outfit`` / ``go``。

        单独成事件而不是塞进 `tool`：生活写入经常由提示词或每日任务触发，
        不一定有对应的功能调用；分开才能看出「日程被改了几次、失败在哪」。
        """
        self.record(
            f"life.{action}",
            ok=ok,
            duration=round(float(duration), 3) if duration is not None else None,
            count=count,
            skipped=skipped or None,
            detail=detail or None,
        )


telemetry = Telemetry()


def prune_old_files(days: int = RETENTION_DAYS) -> int:
    """删除超期数据文件，返回删除数量。日任务调用。"""
    try:
        root = _telemetry_dir()
        cutoff = time.time() - days * 86400
        removed = 0
        for path in root.glob("*.jsonl"):
            try:
                if path.stat().st_mtime < cutoff:
                    os.remove(path)
                    removed += 1
            except OSError:
                continue
        if removed:
            log.info(f"清理了 {removed} 个过期的 Agent 行为数据文件")
        return removed
    except Exception as exc:
        log.debug(f"清理行为数据失败（忽略）：{exc}")
        return 0
