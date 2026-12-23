"""J3：好友与群管理接口的详情、备注与真实群信息。"""

import asyncio
from types import SimpleNamespace
from typing import ClassVar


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


def test_request_list_reads_persisted_friend_and_group_requests(tmp_path, monkeypatch):
    import json

    from ATRI.system.webapi.api.tabs import manage as manage_api
    from ATRI.system.webapi.api.tabs.manage import data_source as manage_ds

    monkeypatch.setattr(manage_ds, "MANAGE_DIR", tmp_path)
    (tmp_path / "friend_add.json").write_text(
        json.dumps(
            {
                "data": {
                    "flag-f1": {
                        "user_id": "10001",
                        "comment": "加个好友",
                        "time": "1700000000",
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (tmp_path / "group_invite.json").write_text(
        json.dumps(
            {
                "data": {
                    "flag-g1": {
                        "user_id": "10002",
                        "comment": "来玩(目标群123456)",
                        "time": "1700000001",
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    endpoint = _endpoint(manage_api.router, "/manage/get_request_list")
    res = asyncio.run(endpoint())
    assert res.suc is True
    assert len(res.data.friend) == 1
    assert res.data.friend[0].flag == "flag-f1"
    assert res.data.friend[0].user_id == "10001"
    assert res.data.friend[0].comment == "加个好友"
    assert "10001" in res.data.friend[0].ava_url
    assert len(res.data.group) == 1
    assert res.data.group[0].flag == "flag-g1"
    assert res.data.group[0].target_group == "123456"


def test_request_list_missing_files_returns_empty(tmp_path, monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api
    from ATRI.system.webapi.api.tabs.manage import data_source as manage_ds

    monkeypatch.setattr(manage_ds, "MANAGE_DIR", tmp_path)
    endpoint = _endpoint(manage_api.router, "/manage/get_request_list")
    res = asyncio.run(endpoint())
    assert res.suc is True
    assert res.data.friend == []
    assert res.data.group == []


def test_update_group_applies_enabled_plugins_and_levels(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api
    from ATRI.system.webapi.api.tabs.manage import data_source as manage_ds
    from ATRI.system.webapi.api.tabs.manage.model import UpdateGroup

    class _Config:
        def __init__(self, disable_group=None):
            self.disable_group = list(disable_group or [])

    configs = {"农场": _Config(), "钓鱼": _Config(["123", "999"])}

    class _FakeServiceTools:
        service_list: ClassVar[dict] = configs

        def __init__(self, service):
            self.service = service

        def load_service_config(self):
            cfg = configs[self.service]
            return _Config(cfg.disable_group)

        def save_service_config(self, cfg):
            configs[self.service] = _Config(cfg.disable_group)

    calls = []

    class _FakeGroupCache:
        def is_enabled(self, group_id):
            return True

    async def fake_enabled(group_id, enabled):
        calls.append(("enabled", group_id, enabled))

    async def fake_level(group_id, user_id, level):
        calls.append(("level", group_id, user_id, level))

    monkeypatch.setattr(manage_ds, "ServiceTools", _FakeServiceTools)
    monkeypatch.setattr(manage_ds.auth_ban, "set_group_enabled", fake_enabled)
    monkeypatch.setattr(manage_ds.auth_ban, "set_user_level", fake_level)
    monkeypatch.setattr(manage_ds.auth_ban, "group_cache", _FakeGroupCache())

    endpoint = _endpoint(manage_api.router, "/manage/update_group")
    res = asyncio.run(
        endpoint(
            UpdateGroup(
                group_id="123",
                enabled=False,
                close_plugins=["农场"],
                user_levels={"10001": 2},
            )
        )
    )
    assert res.suc is True
    assert res.data["enabled"] is False
    assert res.data["close_plugins"] == ["农场"]
    assert res.data["user_levels"] == {"10001": 2}
    assert "123" in configs["农场"].disable_group
    assert "123" not in configs["钓鱼"].disable_group
    assert "999" in configs["钓鱼"].disable_group
    assert ("enabled", "123", False) in calls
    assert ("level", "123", "10001", 2) in calls


def test_update_group_rejects_bad_input(monkeypatch):
    from ATRI.system.webapi.api.tabs import manage as manage_api
    from ATRI.system.webapi.api.tabs.manage import data_source as manage_ds
    from ATRI.system.webapi.api.tabs.manage.model import UpdateGroup

    class _FakeServiceTools:
        service_list: ClassVar[dict] = {"农场": object()}

    monkeypatch.setattr(manage_ds, "ServiceTools", _FakeServiceTools)
    endpoint = _endpoint(manage_api.router, "/manage/update_group")

    empty = asyncio.run(endpoint(UpdateGroup(group_id="123")))
    assert empty.suc is False
    assert empty.code == 400

    unknown = asyncio.run(
        endpoint(UpdateGroup(group_id="123", close_plugins=["不存在"]))
    )
    assert unknown.suc is False
    assert unknown.code == 400

    negative = asyncio.run(
        endpoint(UpdateGroup(group_id="123", user_levels={"10001": -1}))
    )
    assert negative.suc is False
    assert negative.code == 400
