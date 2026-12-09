"""core 测试的公共隔离：鉴权设置、追踪缓冲、封禁快照与临时数据库。"""

import pytest
from tortoise import Tortoise, connections

from ATRI.auth import model as auth_model

_MODELS = (auth_model.BanRecord, auth_model.GroupConsole, auth_model.UserLevel)


async def _detach_tortoise() -> None:
    """把 Tortoise 拉回未初始化状态。

    整个测试会话里 ``nonebug`` 的 lifespan 可能已经用真实配置 init 过一次
    （收集期导入 ``ATRI.system`` 就会注册 startup 钩子）。此时模型带着
    ``_meta.app = "ATRI"``，直接 ``Tortoise.init(app_label="models")`` 会因
    为 app 不匹配把它们全部跳过，查询于是落到上一个连接（真实库）上。
    这里先解绑，保证每次都是干净的临时库。
    """
    if connections._db_config:
        await connections.close_all(discard=True)
    await Tortoise._reset_apps()
    Tortoise._inited = False
    for model in _MODELS:
        model._meta.app = None
        model._meta.default_connection = None


@pytest.fixture
async def auth_db(tmp_path):
    """每个用例一套独立的 SQLite 库，避免污染真实数据。"""
    from ATRI.auth import ban

    saved = {m: (m._meta.app, m._meta.default_connection) for m in _MODELS}
    await _detach_tortoise()
    await Tortoise.init(
        db_url=f"sqlite://{(tmp_path / 'auth.sqlite3').as_posix()}",
        modules={"models": [auth_model]},
    )
    await Tortoise.generate_schemas()
    ban.ban_cache.clear()
    ban.group_cache.clear()
    await ban.refresh_cache()
    await ban.refresh_group_cache()
    try:
        yield
    finally:
        ban.ban_cache.clear()
        ban.group_cache.clear()
        await _detach_tortoise()
        for model, (app, conn) in saved.items():
            model._meta.app = app
            model._meta.default_connection = conn


@pytest.fixture(autouse=True)
def isolated_auth_settings(tmp_path, monkeypatch):
    """把 auth.json 指到用例自己的临时目录，避免读写真实 data/config。"""
    from ATRI.auth import ban as auth_ban
    from ATRI.auth import limit
    from ATRI.auth import settings as auth_settings
    from ATRI.auth.trace import trace_buffer

    monkeypatch.setattr(auth_settings, "SETTINGS_FILE", tmp_path / "auth.json")
    auth_settings.reset_cache()
    trace_buffer.clear()
    limit.reset_all()
    auth_ban.ban_cache.clear()
    auth_ban.group_cache.clear()
    yield
    auth_settings.reset_cache()
    trace_buffer.clear()
    limit.reset_all()
    auth_ban.ban_cache.clear()
    auth_ban.group_cache.clear()
