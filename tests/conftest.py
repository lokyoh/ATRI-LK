import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter as OnebotV11Adapter
from nonebug import NONEBOT_INIT_KWARGS

#: nonebug 的 nonebug_init 会在 fixture 阶段用这份参数调用 nonebot.init
_INIT_KWARGS = {
    "superusers": {"2000000002"},
    "command_start": {""},
}


def pytest_configure(config: pytest.Config):
    config.stash[NONEBOT_INIT_KWARGS] = _INIT_KWARGS
    # 有的测试在收集期就 import 插件包，模块导入时就会 get_driver()；而 nonebug
    # 的 nonebug_init 要等 fixture 阶段，那时才 init 就晚了。init 幂等，先跑一次。
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(**_INIT_KWARGS)


@pytest.fixture(scope="session", autouse=True)
def load_bot(nonebug_init: None):
    driver = nonebot.get_driver()
    driver.register_adapter(OnebotV11Adapter)
    from ATRI.load import load_atri

    load_atri()
