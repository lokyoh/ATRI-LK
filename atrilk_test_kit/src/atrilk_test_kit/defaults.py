DEFAULT_INIT_KWARGS = {
    "superusers": {"2000000002"},
    "command_start": {""},
}


def configure_nonebot(config, kwargs=None) -> dict:
    """把默认的 nonebot 初始化参数写入 pytest 配置；已有配置时不覆盖。"""
    from nonebug import NONEBOT_INIT_KWARGS

    defaults = dict(kwargs or DEFAULT_INIT_KWARGS)
    existing = config.stash.get(NONEBOT_INIT_KWARGS, None)
    if existing is None:
        config.stash[NONEBOT_INIT_KWARGS] = defaults
        return defaults
    return existing


def ensure_nonebot_initialized(kwargs=None) -> None:
    """提前初始化 nonebot，避免收集期导入插件包时 ``get_driver()`` 失败。"""
    import nonebot

    defaults = dict(kwargs or DEFAULT_INIT_KWARGS)
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(**defaults)
