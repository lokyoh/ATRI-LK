from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import re
import shutil
import weakref
from pathlib import Path
from typing import Any

from loguru import logger

from ATRI.exceptions import str_traceback
from ATRI.log import LLM_LOG_EXTRA, LOGGER_DIR, log
from ATRI.utils.datetime import now

from .contents import LLMContent, LLMContents, LLMMessage, LLMMessages, Sys1Content

LLM_LOG_DIR = LOGGER_DIR / "llm"
"""LLM 输入输出日志根目录"""

MAX_LOG_SIZE = "10 MB"
"""单个日志文件上限"""

MAX_RUNS = 3
"""保留最近几次启动的日志文件组"""

MAX_TEXT_CHARS = 100_000
"""单段文本最大记录字符数，超出部分会被截断"""

MAX_RECORD_CHARS = 500_000
"""单次调用记录的最大字符数，避免单条记录把日志文件顶过 10MB"""

DEDUP_MIN_CHARS = 256
"""参与跨调用去重的最小文本长度，短内容通常不值得引用"""

DEDUP_MIN_TAIL = 24
"""续写至少要比原块多这么多字，才值得拆成「引用 + 新增」"""

DEDUP_MAX_FRAGMENTS = 128
"""已写盘的片段上限；超出按最久未用淘汰，对应 txt 一并删除（旧引用会失效）"""

DEDUP_MAX_CHARS = 2_000_000
"""已写盘片段的文本内存上限"""

DEDUP_MAX_PENDING = 128
"""只出现过一次、等着第二次的块上限"""

DEDUP_MAX_PENDING_CHARS = 1_000_000
"""待定块的文本内存上限"""

_LOG_FILE_PATTERN = re.compile(r"^llm-(\d{8}-\d{6}(?:-\d+)?)(?:\..*)?\.log$")
_LEGACY_DIR_PATTERN = re.compile(r"^\d{8}-\d{6}(?:-\d+)?$")

_log_file: Path | None = None
_sink_id: int | None = None
_initialized = False
_atexit_registered = False
_dedup: _FragmentStore | None = None


class _MessageLogState:
    """多轮消息日志的已记录状态。"""

    def __init__(self) -> None:
        self.seen: list[LLMMessage] = []
        self.last_response: str | None = None


_message_states: weakref.WeakKeyDictionary[LLMMessages, _MessageLogState] = (
    weakref.WeakKeyDictionary()
)

_llm_logger = logger.bind(**{LLM_LOG_EXTRA: True})


def _scan_runs(root: Path) -> dict[str, list[Path]]:
    """按启动时间分组扫描日志文件（轮转文件与主文件属于同一组）。"""
    runs: dict[str, list[Path]] = {}
    for path in root.iterdir():
        if not path.is_file():
            continue
        match = _LOG_FILE_PATTERN.match(path.name)
        if match:
            runs.setdefault(match.group(1), []).append(path)
    return runs


def _remove_legacy_run_dirs(root: Path) -> None:
    """清理旧版按启动时间创建的子目录。"""
    for path in root.iterdir():
        if path.is_dir() and _LEGACY_DIR_PATTERN.match(path.name):
            shutil.rmtree(path, ignore_errors=True)


def _new_run_id(root: Path) -> str:
    base = now().strftime("%Y%m%d-%H%M%S")
    existing = _scan_runs(root)
    run_id = base
    index = 1
    while run_id in existing:
        run_id = f"{base}-{index}"
        index += 1
    return run_id


def _prune_runs(root: Path) -> None:
    runs = _scan_runs(root)
    for run_id in sorted(runs)[:-MAX_RUNS]:
        for path in runs[run_id]:
            with contextlib.suppress(OSError):
                path.unlink()
        with contextlib.suppress(OSError):
            shutil.rmtree(root / f"llm-{run_id}-fragments")


def init_llm_log(log_root: Path | None = None) -> Path | None:
    """初始化 LLM 日志，返回本轮日志文件；重复调用不会重复创建。"""
    global _atexit_registered, _dedup, _initialized, _log_file, _sink_id
    if _initialized:
        return _log_file
    _initialized = True
    if not _atexit_registered:
        atexit.register(flush_llm_log)
        _atexit_registered = True
    try:
        root = log_root or LLM_LOG_DIR
        root.mkdir(parents=True, exist_ok=True)
        _remove_legacy_run_dirs(root)
        run_id = _new_run_id(root)
        _log_file = root / f"llm-{run_id}.log"
        _sink_id = logger.add(
            _log_file,
            rotation=MAX_LOG_SIZE,
            enqueue=True,
            encoding="utf-8",
            format="{message}",
            filter=lambda record: bool(record["extra"].get(LLM_LOG_EXTRA)),
            level="INFO",
            backtrace=False,
            diagnose=False,
        )
        _message_states.clear()
        _dedup = _FragmentStore(root / f"llm-{run_id}-fragments")
        _prune_runs(root)
        _log_header()
    except Exception as exc:
        _log_file = None
        _sink_id = None
        log.warning(f"LLM 日志初始化失败: {exc}")
    return _log_file


def shutdown_llm_log() -> None:
    """移除 LLM 日志 sink（主要供测试使用）。"""
    global _dedup, _initialized, _log_file, _sink_id
    if _sink_id is not None:
        with contextlib.suppress(ValueError):
            logger.remove(_sink_id)
    _sink_id = None
    _log_file = None
    _initialized = False
    _dedup = None
    _message_states.clear()


def flush_llm_log() -> None:
    """等待异步日志线程把已写入的内容落盘。"""
    with contextlib.suppress(Exception):
        logger.complete()


def _clip(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[已截断，共 {len(text)} 字符]"


def _log_header() -> None:
    """在本轮日志开头写一次片段目录说明，正文里的引用才找得到原文。"""
    if _log_file is None or _dedup is None:
        return
    _llm_logger.info(
        f"# 重复片段只写一次：[#fN] 表示 {_dedup.cache_dir.name}/fN.txt"
        "（[续写 #fM ← #fN +K 字] 表示本块 = fN.txt 再接上列出的 K 个字；"
        "超出保留上限的片段会被删除，旧引用随之失效）"
    )


def _reset_dedup_fragments() -> None:
    """清空本次日志运行的去重状态（主要供测试使用）。"""
    if _dedup is not None:
        _dedup.reset()
    _message_states.clear()


class _FragmentStore:
    """跨调用去重：重复的长块只写一次，日志里留引用。

    块第一次出现时原文照写并记为待定；第二次出现才写进片段目录，
    这样「只出现一次的历史记录」不会撑爆片段预算。
    """

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.reset()

    def reset(self) -> None:
        self.fragments: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self.heads: dict[str, str] = {}
        self.pending: dict[str, str] = {}
        self.chars = 0
        self.pending_chars = 0
        self._seq = 0
        self._tick = 0
        self._used: dict[str, int] = {}
        self._pending_used: dict[str, int] = {}

    # ---- 对外 ----

    def rewrite(self, text: str) -> str:
        if not text or len(text) < DEDUP_MIN_CHARS:
            return text
        output: list[str] = []
        paragraph: list[str] = []

        def flush() -> None:
            block = "".join(paragraph)
            paragraph.clear()
            output.append(
                block if len(block.strip()) < DEDUP_MIN_CHARS else self._rewrite(block)
            )

        for line in text.splitlines(keepends=True):
            if line.strip():
                paragraph.append(line)
            else:
                flush()
                output.append(line)
        flush()
        return "".join(output)

    # ---- 内部 ----

    def _rewrite(self, block: str) -> str:
        key = hashlib.sha256(block.encode("utf-8")).hexdigest()
        if key in self.fragments:
            self._touch(key)
            return f"[重复 #{self.ids[key]}]\n"
        if key in self.pending:
            del self.pending[key]
            self.pending_chars -= len(block)
            name = self._remember(key, block)
            return f"[片段 #{name}]\n" if name else block

        extended = self._continuation(block)
        if extended is not None:
            return extended
        self._keep_pending(key, block)
        return block

    def _continuation(self, block: str) -> str | None:
        """块是上一个同首行块的延长 → 只写新增部分。"""
        base_key = self.heads.get(self._first_line(block))
        base = self.fragments.get(base_key) if base_key else None
        if not base or not block.startswith(base):
            return None
        tail = block[len(base) :]
        if len(tail) < DEDUP_MIN_TAIL:
            return None
        key = hashlib.sha256(block.encode("utf-8")).hexdigest()
        name = self._remember(key, block)
        if not name:
            return None
        self.heads[self._first_line(block)] = key
        return f"[续写 #{name} ← #{self.ids[base_key]} +{len(tail)} 字]\n{tail}"

    def _remember(self, key: str, block: str) -> str | None:
        """写盘并登记片段（正文不再回写日志，第一次出现时已经完整写过）。"""
        if key in self.ids:
            return self.ids[key]
        while (
            len(self.fragments) >= DEDUP_MAX_FRAGMENTS
            or self.chars + len(block) > DEDUP_MAX_CHARS
        ):
            if not self._evict():
                return None
        self._seq += 1
        name = f"f{self._seq}"
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / f"{name}.txt").write_text(block, encoding="utf-8")
        except OSError as exc:
            log.warning(f"保存 LLM 日志片段失败：{exc}")
            return None
        self.fragments[key] = block
        self.ids[key] = name
        self.chars += len(block)
        self.heads[self._first_line(block)] = key
        self._used[key] = self._next_tick()
        return name

    def _keep_pending(self, key: str, block: str) -> None:
        self.pending[key] = block
        self.pending_chars += len(block)
        self._pending_used[key] = self._next_tick()
        while (
            len(self.pending) > DEDUP_MAX_PENDING
            or self.pending_chars > DEDUP_MAX_PENDING_CHARS
        ):
            oldest = min(self.pending, key=lambda item: self._pending_used[item])
            self.pending_chars -= len(self.pending.pop(oldest))
            self._pending_used.pop(oldest, None)

    def _evict(self) -> bool:
        if not self.fragments:
            return False
        oldest = min(self.fragments, key=lambda item: self._used.get(item, 0))
        self.chars -= len(self.fragments.pop(oldest))
        name = self.ids.pop(oldest, None)
        if name:
            # 内存淘汰要连带删盘：正文只看得到 tail，片段留着就只涨不减。
            try:
                (self.cache_dir / f"{name}.txt").unlink(missing_ok=True)
            except OSError as exc:
                log.warning(f"删除 LLM 日志片段失败（磁盘可能已满）：{exc}")
        self._used.pop(oldest, None)
        for head, key in list(self.heads.items()):
            if key == oldest:
                self.heads.pop(head, None)
        return True

    def _touch(self, key: str) -> None:
        self._used[key] = self._next_tick()

    def _next_tick(self) -> int:
        self._tick += 1
        return self._tick

    @staticmethod
    def _first_line(block: str) -> str:
        return block.split("\n", 1)[0]


def _dedupe_repeated_blocks(text: str) -> str:
    """把重复长块换成片段引用；没有可用片段目录时原样返回。"""
    if _dedup is None:
        return text
    return _dedup.rewrite(text)


def _render_part(part: LLMContent) -> str:
    if part.type == "text":
        return _clip(str(part.content))
    raw = str(part.content)
    return f"[{part.type}: {len(raw)} 字符，内容已省略]"


def _render_contents(content: LLMContents) -> str:
    return "\n".join(_render_part(part) for part in content.contents)


def _render_message(message: LLMMessage) -> str:
    return f"[{message.role}]\n{_render_contents(message.content)}"


def _render_messages(messages: LLMMessages) -> str:
    return "\n".join(_render_message(message) for message in messages.messages)


def _render_messages_delta(messages: LLMMessages, response: Any = None) -> str:
    """多轮消息只记录新增内容，避免重复上一轮提示词和输出。"""
    state = _message_states.get(messages)
    rendered_response = _render_response(response) if response is not None else None
    if state is None:
        state = _MessageLogState()
        state.seen.extend(messages.messages)
        state.last_response = rendered_response
        _message_states[messages] = state
        return _render_messages(messages)

    previous_response = state.last_response
    skipped_response = False
    new_messages: list[LLMMessage] = []
    for message in messages.messages:
        if any(message is seen for seen in state.seen):
            continue
        if (
            not skipped_response
            and previous_response is not None
            and message.role == "assistant"
            and _render_contents(message.content) == previous_response
        ):
            skipped_response = True
            state.seen.append(message)
            continue
        new_messages.append(message)
        state.seen.append(message)
    state.last_response = rendered_response
    if not new_messages:
        return "（本轮无新增内容）"
    return "\n".join(_render_message(message) for message in new_messages)


def _render_log_input(content: Any, response: Any = None) -> str:
    if isinstance(content, LLMMessages):
        return _render_messages_delta(content, response)
    return _dedupe_repeated_blocks(_render_content(content))


def _render_content(content: Any) -> str:
    if isinstance(content, str):
        return _clip(content)
    if isinstance(content, LLMContents):
        return _render_contents(content)
    if isinstance(content, LLMMessages):
        return _render_messages(content)
    if isinstance(content, Sys1Content):
        return _clip(
            json.dumps(content.to_dict(), ensure_ascii=False, indent=2, default=str)
        )
    if isinstance(content, list | tuple):
        return _clip(
            json.dumps(list(content), ensure_ascii=False, indent=2, default=str)
        )
    if isinstance(content, dict):
        return _clip(json.dumps(content, ensure_ascii=False, indent=2, default=str))
    if content is None:
        return ""
    return _clip(str(content))


def _render_response(content: Any) -> str:
    if isinstance(content, str):
        return _clip(content)
    if isinstance(content, Path):
        return str(content)
    if isinstance(content, list | tuple):
        if content and all(isinstance(item, int | float) for item in content):
            return f"[embedding: {len(content)} 维]"
        if content and all(
            isinstance(item, list | tuple)
            and item
            and all(isinstance(value, int | float) for value in item)
            for item in content
        ):
            return f"[embeddings: {len(content)} 条，维度 {len(content[0])}]"
        return _clip(
            json.dumps(list(content), ensure_ascii=False, indent=2, default=str)
        )
    if isinstance(content, dict):
        return _clip(json.dumps(content, ensure_ascii=False, indent=2, default=str))
    if content is None:
        return ""
    return _clip(str(content))


def _render_usage(usage: Any) -> str:
    if usage is None:
        return "无"
    if isinstance(usage, dict):
        prompt = usage.get("prompt_tokens", usage.get("input_tokens", 0))
        output = usage.get("output_tokens", usage.get("completion_tokens", 0))
        cache = usage.get(
            "cache_hit_tokens",
            usage.get(
                "prompt_cache_hit_tokens", usage.get("cachedContentTokenCount", 0)
            ),
        )
        return f"输入={prompt} 输出={output} 缓存命中={cache}"
    prompt = getattr(usage, "prompt_tokens", None)
    if prompt is not None:
        output = getattr(usage, "output_tokens", 0)
        cache = getattr(usage, "cache_hit_tokens", 0)
        return f"输入={prompt} 输出={output} 缓存命中={cache}"
    return str(usage)


def _format_call(
    *,
    model_name: str,
    model_id: str,
    model_type: str,
    event: str,
    duration: float,
    content: Any,
    response: Any = None,
    usage: Any = None,
    error: BaseException | None = None,
) -> str:
    timestamp = now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    trace_id = ""
    try:
        from ATRI import trace as atri_trace

        trace_id = atri_trace.current_id()
    except Exception:
        pass
    if error is None:
        status = f"Tokens: {_render_usage(usage)}"
    else:
        status = f"失败: {type(error).__name__}: {error}"
    lines = [
        "-" * 100,
        (
            f"{timestamp} | trace={trace_id or '-'} | "
            f"模型={model_name} | 模型ID={model_id} | "
            f"类型={model_type} | 事件={event} | 耗时={duration:.3f}s | {status}"
        ),
        "--- 输入 ---",
        _render_log_input(content, response),
    ]
    if error is None:
        lines.extend(["--- 输出 ---", _render_response(response)])
    else:
        lines.extend(["--- 错误 ---", _clip(str_traceback(error))])
    return _clip("\n".join(lines), MAX_RECORD_CHARS)


def log_llm_call(
    *,
    model: Any,
    model_type: str,
    content: Any,
    event: str,
    duration: float,
    response: Any = None,
    usage: Any = None,
    error: BaseException | None = None,
) -> None:
    """记录一次模型调用；任何异常都不会影响调用方。"""
    if not _initialized:
        init_llm_log()
    if _sink_id is None:
        return
    try:
        _llm_logger.info(
            _format_call(
                model_name=getattr(model, "name", "未知模型"),
                model_id=getattr(model, "model", ""),
                model_type=model_type,
                event=event,
                duration=duration,
                content=content,
                response=response,
                usage=usage,
                error=error,
            )
        )
    except Exception as exc:
        log.warning(f"写入 LLM 日志失败: {exc}")
