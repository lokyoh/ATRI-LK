import nonebot

from .configs import Config
from .dir import *  # noqa: F403

__version__ = "YHN-LK0-025"
"""版本号"""
__sub_version__ = "Patch3"
"""次版本号"""
__conf_path = Path(".") / "config.yml"  # noqa: F405
conf_m = Config(__conf_path)

conf = conf_m.config_model
"""机器人设置"""


def asgi():
    return nonebot.get_asgi()


def driver():
    return nonebot.get_driver()


def init():
    conf = conf_m.get_runtime_conf()
    conf.setdefault("driver", "~fastapi+~websockets+~httpx")
    nonebot.init(**conf)
    from nonebot.adapters.onebot.v11 import Adapter
    from nonebot.adapters.qq import Adapter as QQAdapter

    driver().register_adapter(Adapter)
    driver().register_adapter(QQAdapter)
    from ATRI.load import load_atri

    load_atri()
    from .update_guard import clear_rollback

    clear_rollback()


def run():
    log_level = "debug" if conf.BotConfig.debug else "warning"
    nonebot.run(log_level=log_level)
