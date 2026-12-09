"""仪表盘机器人信息的缓存。

回归的问题：WebUI 每次刷新都走 ``/dashboard/get_bot_list``，而它每次都去打
``bot.me()``（QQ 开放平台，几秒起步）、``get_login_info()``、群列表与好友列表。
昵称、头像、群数这些一天都不会变，反复拉纯属浪费——QQ 端因此常常转很久。

做法是把「身份」和「统计」分开：身份走缓存，统计每次实查。
"""

import pytest


def _cache():
    from ATRI.system.webapi.api.tabs.dashboard import cache

    return cache


def _ds():
    from ATRI.system.webapi.api.tabs.dashboard import data_source

    return data_source


@pytest.fixture(autouse=True)
def clean_cache():
    _cache().clear()
    yield
    _cache().clear()


def _identity(self_id="123", **kwargs):
    c = _cache()
    defaults = {
        "self_id": self_id,
        "nickname": "亚托莉",
        "ava_url": "http://example.com/a.png",
        "platform": "qq",
        "group_count": 3,
        "friend_count": 5,
    }
    defaults.update(kwargs)
    return c.Identity(**defaults)


# ------------------------------------------------------------ 基本读写


def test_miss_returns_none():
    assert _cache().get("123") is None


def test_put_then_get():
    c = _cache()
    c.put(_identity())

    got = c.get("123")

    assert got is not None
    assert got.nickname == "亚托莉"
    assert got.group_count == 3


def test_expired_entry_returns_none(monkeypatch):
    c = _cache()
    # 把时钟固定在同一个值上写入，再推后读取——否则 put 里的 _now 和
    # get 里的 _now 取的是两个真实时刻，差值不可控
    monkeypatch.setattr(c, "_now", lambda: 1000.0)
    c.put(_identity(), ttl=1)
    monkeypatch.setattr(c, "_now", lambda: 1005.0)

    assert c.get("123") is None


def test_expired_entry_is_dropped(monkeypatch):
    """过期条目要被清掉，不能越堆越多。"""
    c = _cache()
    monkeypatch.setattr(c, "_now", lambda: 1000.0)
    c.put(_identity(), ttl=1)
    monkeypatch.setattr(c, "_now", lambda: 1005.0)

    c.get("123")

    assert c.stats()["size"] == 0


def test_ttl_zero_disables_cache():
    c = _cache()
    c.put(_identity(), ttl=0)

    assert c.get("123") is None


def test_clear_single_bot():
    c = _cache()
    c.put(_identity("a"))
    c.put(_identity("b"))

    c.clear("a")

    assert c.get("a") is None
    assert c.get("b") is not None


def test_clear_all():
    c = _cache()
    c.put(_identity("a"))
    c.put(_identity("b"))

    c.clear()

    assert c.stats()["size"] == 0


def test_default_ttl_is_reasonable():
    """默认缓存时长得能覆盖反复刷新，又不至于改了昵称迟迟不生效。"""
    assert 60 <= _cache().IDENTITY_TTL <= 3600


# ------------------------------------------------ 身份走缓存、统计每次实查


def test_build_bot_info_reuses_cached_identity(monkeypatch):
    """第二次构建不能再打远端——这是「加载慢」的根治点。

    ``isinstance(bot, QQBot)`` 检查的是**真实的** QQBot 类，伪造类过不去，
    所以这里造一个真实的 QQBot 实例（不连接、不发请求），只替换它的 ``me()``。
    """
    import asyncio

    from nonebot.adapters.qq import Bot as RealQQBot

    ds = _ds()
    c = _cache()
    calls = {"me": 0}

    bot = RealQQBot.__new__(RealQQBot)
    bot.self_id = "qq-1"

    async def fake_me():
        calls["me"] += 1

        class U:
            username = "亚托莉"
            avatar = "http://a"

        return U()

    monkeypatch.setattr(bot, "me", fake_me, raising=False)

    async def fake_group_list(b):
        return []

    async def fake_friend_list(b):
        return []

    monkeypatch.setattr(ds.BotUtils, "get_group_list", fake_group_list)
    monkeypatch.setattr(ds.BotUtils, "get_friend_list", fake_friend_list)
    monkeypatch.setattr(ds, "ServiceStatistics", _zero_stats())
    monkeypatch.setattr(ds, "MessageStatistics", _zero_stats())
    # 只放这一台机器人，get_bot_list 才只构建它
    monkeypatch.setattr(ds.nonebot, "get_bots", lambda: {"qq-1": bot})

    asyncio.run(ds.ApiDataSource.get_bot_list())
    first_me = calls["me"]
    asyncio.run(ds.ApiDataSource.get_bot_list())

    assert first_me == 1, "第一次应当去拉远端"
    assert calls["me"] == 1, "第二次必须命中缓存，不能再打 bot.me()"
    assert c.get("qq-1") is not None


def test_cached_identity_survives_rebuild(monkeypatch):
    ds = _ds()
    c = _cache()
    c.put(_identity("s1", nickname="缓存名"))

    async def fake_group(bot):
        return [1, 2, 3]

    async def fake_friend(bot):
        return [1]

    class FakeOneBot:
        self_id = "s1"

    monkeypatch.setattr(
        ds, "BotUtils", _utils(fake_group, fake_friend, login_name="远端名")
    )
    monkeypatch.setattr(ds, "ServiceStatistics", _zero_stats())
    monkeypatch.setattr(ds, "MessageStatistics", _zero_stats())

    import asyncio

    info = asyncio.run(ds.ApiDataSource._ApiDataSource__build_bot_info(FakeOneBot()))

    assert info.nickname == "缓存名", "命中缓存时不该用远端的值"
    assert info.group_count == 3, "群数来自缓存"


def _zero_stats():
    class Q:
        def filter(self, *args, **kwargs):
            return self

        async def count(self):
            return 0

    return Q()


def _utils(group, friend, login_name="名字"):
    class U:
        @staticmethod
        async def get_group_list(bot):
            return await group(bot)

        @staticmethod
        async def get_friend_list(bot):
            return await friend(bot)

        @staticmethod
        def get_user_avatar_url(uid, platform, appid=None):
            return "http://a"

    return U
