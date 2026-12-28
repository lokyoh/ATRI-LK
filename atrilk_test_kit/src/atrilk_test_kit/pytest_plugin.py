import pytest

from .defaults import (
    DEFAULT_INIT_KWARGS,
    configure_nonebot,
    ensure_nonebot_initialized,
)


def pytest_configure(config: pytest.Config) -> None:
    from nonebug import NONEBOT_INIT_KWARGS

    configure_nonebot(config, DEFAULT_INIT_KWARGS)
    ensure_nonebot_initialized(
        config.stash.get(NONEBOT_INIT_KWARGS, DEFAULT_INIT_KWARGS)
    )


@pytest.fixture(scope="session")
def atrilk_onebot_adapter(nonebug_init):
    """为测试会话注册 OneBot v11 适配器。"""
    import nonebot
    from nonebot.adapters.onebot.v11 import Adapter

    driver = nonebot.get_driver()
    if Adapter.get_name() not in driver._adapters:
        driver.register_adapter(Adapter)
    return Adapter


@pytest.fixture(scope="session")
def atrilk_load_atri(nonebug_init, atrilk_onebot_adapter):
    """加载 ATRI-LK 的系统模块与插件，供集成型插件测试直接使用。"""
    from ATRI.load import load_atri

    load_atri()
    return True
