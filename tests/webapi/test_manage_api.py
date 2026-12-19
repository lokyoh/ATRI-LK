"""J3：好友与群管理接口的详情、备注与真实群信息。"""

import asyncio
from types import SimpleNamespace


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def _friend(user_id, nickname="", remark=""):
    return SimpleNamespace(user_id=user_id, nickname=nickname, remark=remark)


def test_friend_list_includes_remark(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api

    friends = [
        _friend(10001, "小明", "老板"),
        _friend(10002, "小红"),
    ]
    monkeypatch.setattr(manage_api.nonebot, "get_bot", lambda bot_id: object())

    async def fake_friends(bot):
        return friends

    monkeypatch.setattr(manage_api.BotUtils, "get_friend_list", fake_friends)

    endpoint = _endpoint(manage_api.router, "/manage/get_friend_list")
    res = asyncio.run(endpoint(bot_id="1"))
    assert res.suc is True
    assert res.data[0].remark == "老板"
    assert res.data[1].remark == ""


def test_friend_detail_matches_string_id_and_remark(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api

    friends = [_friend(10001, "小明", "老板")]
    monkeypatch.setattr(manage_api.nonebot, "get_bot", lambda bot_id: object())

    async def fake_friends(bot):
        return friends

    monkeypatch.setattr(manage_api.BotUtils, "get_friend_list", fake_friends)

    endpoint = _endpoint(manage_api.router, "/manage/get_friend_detail")
    res = asyncio.run(endpoint(bot_id="1", user_id="10001"))
    assert res.suc is True
    assert res.data.user_id == "10001"
    assert res.data.nickname == "小明"
    assert res.data.remark == "老板"

    missing = asyncio.run(endpoint(bot_id="1", user_id="99999"))
    assert missing.data is None
    assert missing.warning


def test_group_detail_uses_bot_group_info(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api

    class _Bot:
        async def get_group_info(self, group_id):
            assert group_id == 123456
            return {
                "group_name": "测试群",
                "member_count": 12,
                "max_member_count": 200,
            }

    monkeypatch.setattr(manage_api.nonebot, "get_bot", lambda bot_id: _Bot())

    endpoint = _endpoint(manage_api.router, "/manage/get_group_detail")
    res = asyncio.run(endpoint(group_id="123456", bot_id="1"))
    assert res.suc is True
    assert res.data.name == "测试群"
    assert res.data.member_count == 12
    assert res.data.max_member_count == 200


def test_group_detail_falls_back_to_group_list(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api

    class _Bot:
        async def get_group_info(self, group_id):
            raise RuntimeError("unsupported")

    async def fake_groups(bot):
        return [
            SimpleNamespace(
                group_id=123456,
                group_name="列表群",
                member_count=5,
                max_member_count=100,
            )
        ]

    monkeypatch.setattr(manage_api.nonebot, "get_bots", lambda: {"1": _Bot()})
    monkeypatch.setattr(manage_api.BotUtils, "get_group_list", fake_groups)

    endpoint = _endpoint(manage_api.router, "/manage/get_group_detail")
    res = asyncio.run(endpoint(group_id="123456"))
    assert res.suc is True
    assert res.data.name == "列表群"
    assert res.data.member_count == 5
    assert res.data.max_member_count == 100


def test_manage_menu_is_registered():
    from ATRI.system.webapi.api.menu.data_source import default_menus

    modules = {item.module: item for item in default_menus}
    assert modules["manage"].router == "/manage"
    assert modules["manage"].name


def test_group_detail_offline_bot_falls_back_to_empty(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api

    def fake_get_bot(bot_id):
        raise KeyError(bot_id)

    monkeypatch.setattr(manage_api.nonebot, "get_bot", fake_get_bot)

    endpoint = _endpoint(manage_api.router, "/manage/get_group_detail")
    res = asyncio.run(endpoint(group_id="999", bot_id="missing"))
    assert res.suc is True
    assert res.data.name == ""
    assert res.data.member_count == 0
    assert res.data.max_member_count == 0
