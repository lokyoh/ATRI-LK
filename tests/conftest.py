import pytest

from atrilk_test_kit.defaults import configure_nonebot, ensure_nonebot_initialized

_INIT_KWARGS = {
    "superusers": {"2000000002"},
    "command_start": {""},
}


def pytest_configure(config: pytest.Config):
    configure_nonebot(config, _INIT_KWARGS)
    ensure_nonebot_initialized(_INIT_KWARGS)


@pytest.fixture(scope="session", autouse=True)
def load_bot(nonebug_init: None):
    import nonebot
    from nonebot.adapters.onebot.v11 import Adapter as OnebotV11Adapter

    driver = nonebot.get_driver()
    driver.register_adapter(OnebotV11Adapter)
    from ATRI.load import load_atri

    load_atri()
