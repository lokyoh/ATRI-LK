from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from loguru import logger

from ATRI.exceptions import str_traceback
from ATRI.log import LLM_LOG_EXTRA, LOGGER_DIR, log
from ATRI.utils.datetime import now

from .contents import LLMContent, LLMContents, LLMMessages, Sys1Content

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

DEDUP_MAX_FRAGMENTS = 64
"""每次进程最多保留的去重片段数"""

DEDUP_MAX_CHARS = 2_000_000
"""去重字典的文本内存上限"""

_LOG_FILE_PATTERN = re.compile(r"^llm-(\d{8}-\d{6}(?:-\d+)?)(?:\..*)?\.log$")
_LEGACY_DIR_PATTERN = re.compile(r"^\d{8}-\d{6}(?:-\d+)?$")

_log_file: Path | None = None
_sink_id: int | None = None
_initialized = False
_atexit_registered = False
_dedup_fragments: dict[str, str] = {}
_dedup_chars = 0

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
    global _atexit_registered, _initialized, _log_file, _sink_id
    if _initialized:
        return _log_file
    _initialized = True
    _reset_dedup_fragments()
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
        _prune_runs(root)
    except Exception as exc:
        _log_file = None
        _sink_id = None
        log.warning(f"LLM 日志初始化失败: {exc}")
    return _log_file


def shutdown_llm_log() -> None:
    """移除 LLM 日志 sink（主要供测试使用）。"""
    global _initialized, _log_file, _sink_id
    if _sink_id is not None:
        with contextlib.suppress(ValueError):
            logger.remove(_sink_id)
    _sink_id = None
    _log_file = None
    _initialized = False
    _reset_dedup_fragments()


def flush_llm_log() -> None:
    """等待异步日志线程把已写入的内容落盘。"""
    with contextlib.suppress(Exception):
        logger.complete()


def _clip(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[已截断，共 {len(text)} 字符]"


def _reset_dedup_fragments() -> None:
    """清空本次日志运行的去重字典。"""
    global _dedup_chars
    _dedup_fragments.clear()
    _dedup_chars = 0


def _fragment_cache_dir() -> Path | None:
    if _log_file is None:
        return None
    return _log_file.parent / f"{_log_file.stem}-fragments"


def _store_fragment(digest: str, block: str) -> str | None:
    """记录片段定义，并返回可持久搜索的 ID。"""
    global _dedup_chars
    cache_dir = _fragment_cache_dir()
    if cache_dir is None:
        return None
    key = digest
    suffix = 1
    while key in _dedup_fragments and _dedup_fragments[key] != block:
        key = f"{digest}-{suffix}"
        suffix += 1
    if key in _dedup_fragments:
        return key
    if (
        len(_dedup_fragments) >= DEDUP_MAX_FRAGMENTS
        or _dedup_chars + len(block) > DEDUP_MAX_CHARS
    ):
        return None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / f"{key}.txt").write_text(block, encoding="utf-8")
    except OSError as exc:
        log.warning(f"保存 LLM 日志片段失败：{exc}")
        return None
    _dedup_fragments[key] = block
    _dedup_chars += len(block)
    return key


def _dedupe_repeated_blocks(text: str) -> str:
    """把重复长段落替换为可在本次日志文件组中查找的片段引用。"""
    if not text or len(text) < DEDUP_MIN_CHARS:
        return text
    cache_dir = _fragment_cache_dir()
    if cache_dir is None:
        return text

    output: list[str] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        block = "".join(paragraph)
        paragraph.clear()
        if len(block.strip()) < DEDUP_MIN_CHARS:
            output.append(block)
            return

        digest = hashlib.sha256(block.encode("utf-8")).hexdigest()
        key = digest
        suffix = 1
        while key in _dedup_fragments and _dedup_fragments[key] != block:
            key = f"{digest}-{suffix}"
            suffix += 1
        if key in _dedup_fragments:
            output.append(
                f"[重复片段引用: sha256:{key}，原文见 {cache_dir.name}/{key}.txt]\n"
            )
            return

        stored_id = _store_fragment(digest, block)
        if stored_id is None:
            output.append(block)
            return
        output.append(f"[片段定义: sha256:{stored_id}]\n")
        output.append(block)

    for line in text.splitlines(keepends=True):
        if line.strip():
            paragraph.append(line)
        else:
            flush_paragraph()
            output.append(line)
    flush_paragraph()
    return "".join(output)


def _render_part(part: LLMContent) -> str:
    if part.type == "text":
        return _clip(str(part.content))
    raw = str(part.content)
    return f"[{part.type}: {len(raw)} 字符，内容已省略]"


def _render_contents(content: LLMContents) -> str:
    return "\n".join(_render_part(part) for part in content.contents)


def _render_messages(messages: LLMMessages) -> str:
    return "\n".join(
        f"[{message.role}]\n{_render_contents(message.content)}"
        for message in messages.messages
    )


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
    if error is None:
        status = f"Tokens: {_render_usage(usage)}"
    else:
        status = f"失败: {type(error).__name__}: {error}"
    lines = [
        "-" * 100,
        (
            f"{timestamp} | 模型={model_name} | 模型ID={model_id} | "
            f"类型={model_type} | 事件={event} | 耗时={duration:.3f}s | {status}"
        ),
        "--- 输入 ---",
        _dedupe_repeated_blocks(_render_content(content)),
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
