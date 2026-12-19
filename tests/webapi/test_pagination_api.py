"""J2：manage / stats / logs 列表接口的 index/size 分页。"""

import asyncio
from types import SimpleNamespace

import pytest


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def test_normalize_page_and_paginate():
    from ATRI.system.webapi.base_model import normalize_page, paginate

    assert normalize_page(None, None) is None
    assert normalize_page(None, 10) == (1, 10)
    assert normalize_page(2, None) == (2, 20)

    items = list(range(25))
    assert paginate(items, None, None) is items
    page = paginate(items, 2, 10)
    assert page == {"total": 25, "index": 2, "size": 10, "items": list(range(10, 20))}

    with pytest.raises(ValueError):
        normalize_page(0, 10)
    with pytest.raises(ValueError):
        normalize_page(1, 0)
    with pytest.raises(ValueError):
        normalize_page(1, 10000)


def test_lkbot_users_pagination_preserves_plain_list(monkeypatch):
    from ATRI.system.webapi.api.tabs import lkbuser
    from ATRI.system.webapi.api.tabs.lkbuser import LkUserInfo

    entries = [("u1", "甲"), ("u2", "乙"), ("u3", "丙")]

    class _Users:
        def __init__(self):
            self._ids = dict(entries)
            self._bindings = {}

        @staticmethod
        def load_user_data(user_id):
            return SimpleNamespace(lvl=1, exp=0, left_exp=0, money=0, love=0)

    def fake_to_info(user_id, name):
        return LkUserInfo(
            id=user_id,
            name=name,
            level=1,
            exp=0,
            left_exp=0,
            money=0,
            love=0,
            signdays=0,
            lastsign="",
            is_master=False,
        )

    monkeypatch.setattr(lkbuser, "users", _Users())
    monkeypatch.setattr(lkbuser, "_to_info", fake_to_info)
    endpoint = _endpoint(lkbuser.router, "/lkbot/get_users")

    plain = asyncio.run(endpoint())
    assert plain.suc is True
    assert isinstance(plain.data, list)
    assert len(plain.data) == 3

    paged = asyncio.run(endpoint(index=2, size=2))
    assert paged.suc is True
    assert paged.data["total"] == 3
    assert paged.data["index"] == 2
    assert [u.id for u in paged.data["items"]] == ["u3"]

    bad = asyncio.run(endpoint(index=0, size=2))
    assert bad.suc is False
    assert bad.code == 400


def test_manage_list_pagination(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api

    groups = [SimpleNamespace(group_id=i, group_name=f"群{i}") for i in range(1, 4)]
    friends = [SimpleNamespace(user_id=i, nickname=f"友{i}") for i in range(1, 4)]

    monkeypatch.setattr(manage_api.nonebot, "get_bot", lambda bot_id: object())

    async def fake_groups(bot):
        return groups

    async def fake_friends(bot):
        return friends

    monkeypatch.setattr(manage_api.BotUtils, "get_group_list", fake_groups)
    monkeypatch.setattr(manage_api.BotUtils, "get_friend_list", fake_friends)

    group_endpoint = _endpoint(manage_api.router, "/manage/get_group_list")
    plain = asyncio.run(group_endpoint(bot_id="1"))
    assert isinstance(plain.data, list)
    assert len(plain.data) == 3

    paged = asyncio.run(group_endpoint(bot_id="1", index=1, size=2))
    assert paged.data["total"] == 3
    assert len(paged.data["items"]) == 2
    assert paged.data["items"][0].group_id == "1"

    friend_endpoint = _endpoint(manage_api.router, "/manage/get_friend_list")
    paged = asyncio.run(friend_endpoint(bot_id="1", index=2, size=2))
    assert paged.data["total"] == 3
    assert [f.user_id for f in paged.data["items"]] == ["3"]

    bad = asyncio.run(friend_endpoint(bot_id="1", index=0, size=2))
    assert bad.suc is False
    assert bad.code == 400


def test_stats_list_pagination(monkeypatch):
    from ATRI.system.webapi.api.tabs.main import data_source
    from ATRI.system.webapi.api.tabs.main import router as main_router

    async def fake_active(date_type=None, bot_id=None):
        return [f"g{i}" for i in range(1, 4)]

    async def fake_hot(date_type=None, bot_id=None):
        return [f"p{i}" for i in range(1, 4)]

    monkeypatch.setattr(data_source.ApiDataSource, "get_active_group", fake_active)
    monkeypatch.setattr(data_source.ApiDataSource, "get_hot_plugin", fake_hot)

    active = _endpoint(main_router, "/main/get_active_group")
    plain = asyncio.run(active())
    assert isinstance(plain.data, list)
    paged = asyncio.run(active(index=1, size=2))
    assert paged.data["total"] == 3
    assert paged.data["items"] == ["g1", "g2"]

    hot = _endpoint(main_router, "/main/get_hot_plugin")
    paged_hot = asyncio.run(hot(index=2, size=2))
    assert paged_hot.data["items"] == ["p3"]


def test_plugin_list_pagination(monkeypatch):
    from ATRI.system.webapi.api.tabs.plugin_manage import router
    from ATRI.system.webapi.api.tabs.plugin_manage.data_source import ApiDataSource

    async def fake_list(plugin_type):
        return [{"id": i, "plugin_name": f"p{i}"} for i in range(3)]

    monkeypatch.setattr(
        ApiDataSource,
        "get_plugin_list",
        classmethod(lambda cls, plugin_type: fake_list(plugin_type)),
    )

    endpoint = _endpoint(router, "/plugin/get_plugin_list")
    plain = asyncio.run(endpoint(plugin_type=None))
    assert isinstance(plain.data, list)
    paged = asyncio.run(endpoint(plugin_type=None, index=2, size=2))
    assert paged.data["total"] == 3
    assert paged.data["items"] == [{"id": 2, "plugin_name": "p2"}]


def test_logs_files_and_history_pagination(monkeypatch, tmp_path):
    from ATRI.system.webapi.api.logs import history

    (tmp_path / "info").mkdir()
    for name in ("b.log", "a.log", "c.log"):
        (tmp_path / "info" / name).write_text("x\n", encoding="utf-8")

    log_file = tmp_path / "info" / "a.log"
    log_file.write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")
    monkeypatch.setattr(history, "LOGGER_DIR", tmp_path)

    files_endpoint = history.list_log_files
    plain = asyncio.run(files_endpoint())
    assert isinstance(plain.data, list)
    assert len(plain.data) == 3

    paged = asyncio.run(files_endpoint(index=2, size=2))
    assert paged.data["total"] == 3
    assert [item["name"] for item in paged.data["items"]] == ["c.log"]

    bad = asyncio.run(files_endpoint(index=0, size=2))
    assert bad.suc is False
    assert bad.code == 400

    result = asyncio.run(
        history.query_history(
            log_type="info", name="a.log", index=2, size=2, keyword="line"
        )
    )
    assert result.suc is True
    assert result.data["total"] == 5
    assert result.data["page"] == 2
    assert result.data["index"] == 2
    assert result.data["lines"] == ["line3", "line4"]
