import sys
from datetime import datetime
from pathlib import Path

from nonebot.log import logger as log

from ATRI import conf

LOGGER_DIR = Path(".") / "data" / "logs"
LOGGER_DIR.mkdir(exist_ok=True, parents=True)

LLM_LOG_EXTRA = "llm_io"
"""LLM 独立日志的标记，主日志会忽略带有该标记的记录"""

PLUGIN_LOG_EXTRA = "plugin"
"""插件日志的标记。``get_plugin_logger()`` 绑定，sink 用它改名与按插件过滤。"""

_PLUGIN_LEVELS: dict[str, int] = {}
"""插件单独日志级别：插件名 -> loguru 级别号；没有条目时跟随 sink 默认级别。"""

_NOW_TIME = datetime.now().strftime("%Y%m%d-%H")

_LOG_FORMAT = (
    "\033[36mATRI\033[0m "
    "| <g>{time:MM-DD HH:mm:ss}</g> "
    "| <lvl>{level}</lvl> "
    "<c><u>{name}</u></c> >> "
    "{message}"
)


def _level_no(level: str | int | None) -> int:
    if level is None:
        return 0
    if isinstance(level, int):
        return level
    try:
        return log.level(str(level).upper()).no
    except (KeyError, ValueError) as exc:
        raise ValueError(f"未知的日志级别：{level}") from exc


def set_plugin_level(plugin: str, level: str | int | None) -> int | None:
    """设置某个插件的日志级别；``level=None`` 表示恢复跟随默认。

    返回设置前的级别号（没有单独设置时返回 ``None``）。级别只影响日志过滤，
    不需要重建 sink，改动立即生效。
    """
    name = str(plugin or "").strip()
    if not name:
        raise ValueError("插件名不能为空")
    previous = _PLUGIN_LEVELS.get(name)
    if level is None:
        _PLUGIN_LEVELS.pop(name, None)
    else:
        _PLUGIN_LEVELS[name] = _level_no(level)
    return previous


def get_plugin_level(plugin: str) -> int | None:
    """返回插件单独设置的级别号；没有设置时返回 ``None``。"""
    return _PLUGIN_LEVELS.get(str(plugin or "").strip())


def get_plugin_logger(name: str):
    """取得绑定到某个插件的 logger。

    ``log.bind`` 返回新的 logger，调用点不需要关心名字冲突；日志行会带上
    ``plugin=<name>``，主日志的格式名也会显示成 ``plugin.<name>``。
    """
    return log.bind(**{PLUGIN_LOG_EXTRA: str(name or "").strip()})


class LoguruNameDealer:
    """日志过滤器：统一短名、按插件改名，并执行全局 / 插件的级别下限。"""

    def __init__(self, min_level: str | int | None = None):
        self.min_level = _level_no(min_level) if min_level is not None else 0

    def __call__(self, record):
        if record["extra"].get(LLM_LOG_EXTRA):
            # LLM 输入输出使用 data/logs/llm 下的独立日志，不进入主日志
            return False

        plugin = record["extra"].get(PLUGIN_LOG_EXTRA)
        if plugin:
            plugin = str(plugin)
            record["name"] = f"plugin.{plugin}"
            floor = _PLUGIN_LEVELS.get(plugin, self.min_level)
        else:
            log_handle = record["name"]
            if "nonebot.plugin.manager" in log_handle:
                plugin_name = log_handle.split(".")[-1]
                record["name"] = f"plugin.{plugin_name}"
            elif log_handle.startswith("plugin."):
                # record 会被多个 sink 共享，短名已处理过则保持幂等
                pass
            else:
                record["name"] = record["name"].split(".")[0]
            floor = self.min_level

        level = record.get("level")
        if level is not None and level.no < floor:
            return False
        return record


log.remove()
log.add(
    sys.stdout,
    # sink 放到 DEBUG，由过滤器执行全局默认级别；这样某个插件单独调到
    # DEBUG 时能立刻看到，而其他插件的 DEBUG 仍被挡掉。
    level="DEBUG",
    colorize=True,
    filter=LoguruNameDealer(min_level="DEBUG" if conf.BotConfig.debug else "INFO"),
    format=_LOG_FORMAT,
)

log.add(
    LOGGER_DIR / "info" / f"{_NOW_TIME}.log",
    rotation="10 MB",
    enqueue=True,
    level="INFO",
    encoding="utf-8",
    filter=LoguruNameDealer(),
    format=_LOG_FORMAT,
)

log.add(
    LOGGER_DIR / "warning" / f"{_NOW_TIME}.log",
    rotation="10 MB",
    enqueue=True,
    level="WARNING",
    encoding="utf-8",
    filter=LoguruNameDealer(),
    format=_LOG_FORMAT,
)

log.add(
    LOGGER_DIR / "error" / f"{_NOW_TIME}.log",
    rotation="10 MB",
    enqueue=True,
    level="ERROR",
    encoding="utf-8",
    filter=LoguruNameDealer(),
    format=_LOG_FORMAT,
)

log.add(
    LOGGER_DIR / "debug" / f"{_NOW_TIME}.log",
    rotation="10 MB",
    enqueue=True,
    level="DEBUG",
    encoding="utf-8",
    filter=LoguruNameDealer(),
    format=_LOG_FORMAT,
)
