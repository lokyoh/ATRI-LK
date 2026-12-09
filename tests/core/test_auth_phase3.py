"""阶段 3：封禁记录、群控制台与用户等级。

覆盖：

- ``BanRecord`` 的写入 / 解封 / 过期清理；
- 旧 JSON 黑名单迁移的幂等性；
- ``GlobalStatus`` / ``BotStatus`` 通过封禁快照判定；
- 群开关与用户等级门槛；
- WebUI 全局配置接口仍读写 ``Statu``，内部落到封禁记录；
- 管理服务的封禁接口保留原方法名并支持时长 / 原因 / 操作者。
"""

import json

import pytest

from ATRI.auth import ban
from ATRI.auth.model import BanRecord
from ATRI.auth.reason import BlockReason
from ATRI.bot.status import BotStatus, GlobalStatus, Statu
from ATRI.dir import CONFIG_DIR
from ATRI.service import Service, ServiceConfig, ServiceTools


class FakeBot:
    self_id = "10000"


@pytest.fixture(autouse=True)
async def _auth_db(auth_db):
    """所有用例都需要临时数据库；具体建库逻辑在 ``tests/core/conftest.py``。"""
    yield


@pytest.fixture
def clean_status(monkeypatch):
    monkeypatch.setattr(GlobalStatus, "status", Statu())
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )


@pytest.fixture
def probe_service():
    name = "__auth_phase3_probe__"
    Service(name, "phase3 probe", "0", Service.ServiceType.OTHER)
    tools = ServiceTools(name)
    try:
        yield name, tools
    finally:
        tools.del_service()
        ServiceTools.service_list.pop(name, None)
        (CONFIG_DIR / f"{name}.json").unlink(missing_ok=True)


@pytest.fixture
def clock(monkeypatch):
    value = [1000.0]
    monkeypatch.setattr(ban, "_now", lambda: value[0])
    return value


# ------------------------------------------------------------ 封禁记录


async def test_ban_expires(clock):
    await ban.ban(ban.TARGET_USER, "1", minutes=10, reason="刷屏", operator_id="9")

    assert ban.ban_cache.is_banned("user", "1")
    assert ban.ban_cache.expires_at("user", "1") == 1600.0

    clock[0] = 1601.0
    assert not ban.ban_cache.is_banned("user", "1")
    assert ban.ban_cache.expires_at("user", "1") is None


async def test_ban_permanent_never_expires(clock):
    await ban.ban(ban.TARGET_USER, "1")

    assert ban.ban_cache.expires_at("user", "1") == 0
    clock[0] += 10**9
    assert ban.ban_cache.is_banned("user", "1")


async def test_unban_revokes_all_records():
    await ban.ban(ban.TARGET_USER, "1")
    await ban.ban(ban.TARGET_USER, "1", source=ban.SOURCE_LEGACY)

    assert await ban.unban(ban.TARGET_USER, "1") == 2
    assert not ban.ban_cache.is_banned("user", "1")
    assert await ban.unban(ban.TARGET_USER, "1") == 0


async def test_reban_reuses_record(clock):
    await ban.ban(ban.TARGET_USER, "1", minutes=1)
    await ban.unban(ban.TARGET_USER, "1")
    await ban.ban(ban.TARGET_USER, "1", minutes=5)

    assert await BanRecord.filter(target_type="user", target_id="1").count() == 1
    assert ban.ban_cache.is_banned("user", "1")


async def test_purge_expired(clock):
    await ban.ban(ban.TARGET_USER, "1", minutes=1)
    await ban.ban(ban.TARGET_USER, "2")

    clock[0] += 61
    assert await ban.purge_expired() == 1
    assert not ban.ban_cache.is_banned("user", "1")
    assert ban.ban_cache.is_banned("user", "2")


async def test_apply_blacklists_is_full_set():
    await ban.apply_blacklists(["1"], ["2"])
    assert ban.ban_cache.active_ids("user") == ["1"]
    assert ban.ban_cache.active_ids("group") == ["2"]

    await ban.apply_blacklists(["3"], [])
    assert ban.ban_cache.active_ids("user") == ["3"]
    assert ban.ban_cache.active_ids("group") == []


# ------------------------------------------------------------ 旧数据迁移


async def test_migrate_legacy_bans_once(monkeypatch):
    from ATRI.auth import migrate

    monkeypatch.setattr(BotStatus, "get_bot_status", classmethod(lambda cls: {}))
    monkeypatch.setattr(
        GlobalStatus,
        "status",
        Statu(user_black_list=["111"], group_black_list=["222"]),
    )

    assert await migrate.migrate_legacy_bans() >= 2
    assert await migrate.migrate_legacy_bans() == 0

    assert ban.ban_cache.is_banned("user", "111")
    assert ban.ban_cache.is_banned("group", "222")
    records = await BanRecord.filter(source=ban.SOURCE_LEGACY).all()
    assert {r.target_id for r in records} == {"111", "222"}


# ------------------------------------------------------------ 全局 / 机器人状态


async def test_global_status_reads_ban_cache(clean_status):
    await ban.ban(ban.TARGET_USER, "123")
    await ban.ban(ban.TARGET_GROUP, "456")

    assert GlobalStatus.check_blocked("123", None) is BlockReason.USER_BANNED
    assert GlobalStatus.check_blocked("999", "456") is BlockReason.GROUP_BANNED

    await ban.unban(ban.TARGET_USER, "123")
    await ban.unban(ban.TARGET_GROUP, "456")
    assert GlobalStatus.check_blocked("123", "456") is None


async def test_bot_status_reads_ban_cache(monkeypatch):
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )
    await ban.ban(ban.TARGET_USER, "123")

    assert BotStatus.check_blocked("10000", "123") is BlockReason.USER_BANNED


async def test_global_status_falls_back_to_legacy_json(clean_status):
    # 快照未加载时退回旧名单，避免启动瞬间黑名单失效
    ban.ban_cache.clear()
    GlobalStatus.status = Statu(user_black_list=["123"])

    assert GlobalStatus.check_blocked("123", None) is BlockReason.USER_BANNED


# ------------------------------------------------------------ 群控制台与等级


async def test_group_console_disabled(clean_status):
    await ban.set_group_enabled("456", False)

    assert GlobalStatus.check_blocked("123", "456") is BlockReason.GROUP_DISABLED

    assert await ban.toggle_group_enabled("456") is True
    assert GlobalStatus.check_blocked("123", "456") is None


async def test_user_level_gate(probe_service):
    name, tools = probe_service
    tools.save_service_config(ServiceConfig(min_level=3))

    await ban.set_user_level("456", "123", 2)
    assert tools.check_service("123", "456") is BlockReason.USER_LEVEL_TOO_LOW

    await ban.set_user_level("456", "123", 3)
    assert tools.check_service("123", "456") is None
    # 私聊没有群等级概念，不做门槛校验
    assert tools.check_service("123", "") is None


async def test_group_levels_listing():
    await ban.set_user_level("456", "123", 5)
    await ban.set_user_level("456", "789", 1)
    await ban.set_user_level("999", "123", 9)

    assert ban.group_cache.levels_in("456") == {"123": 5, "789": 1}


# ------------------------------------------------------------ 管理服务接口


async def test_bot_manager_block_user_with_duration(clock):
    from ATRI.system.manage.data_source import BotManager

    await BotManager.block_user(
        "123", duration_minutes=60, reason="测试", operator_id="9"
    )

    record = await BanRecord.get(
        target_type="user", target_id="123", source=ban.SOURCE_MANUAL
    )
    assert record.reason == "测试"
    assert record.operator_id == "9"
    assert record.expires_at == 4600.0
    assert ban.ban_cache.is_banned("user", "123")

    await BotManager.unblock_user("123")
    assert not ban.ban_cache.is_banned("user", "123")


async def test_bot_manager_unblock_missing_raises():
    from ATRI.system.manage.data_source import BotManager

    with pytest.raises(Exception, match="不存在"):
        await BotManager.unblock_user("404")


# ------------------------------------------------------------ WebUI 兼容接口


async def test_webapi_global_config_roundtrip(monkeypatch, tmp_path, clean_status):
    from ATRI.bot import status as bot_status
    from ATRI.system.webapi.api.tabs.main import (
        get_global_config,
        update_global_config,
    )

    monkeypatch.setattr(
        bot_status, "GLOBAL_STATUS_FILE_PATH", tmp_path / "global_status.json"
    )

    result = await update_global_config(
        Statu(user_black_list=["123"], group_black_list=["456"])
    )
    assert result.suc
    assert ban.ban_cache.is_banned("user", "123")
    assert ban.ban_cache.is_banned("group", "456")

    current = await get_global_config()
    assert current.suc
    assert current.data.user_black_list == ["123"]
    assert current.data.group_black_list == ["456"]

    result = await update_global_config(Statu())
    assert result.suc
    assert not ban.ban_cache.is_banned("user", "123")
    assert not ban.ban_cache.is_banned("group", "456")

    saved = json.loads((tmp_path / "global_status.json").read_text(encoding="utf-8"))
    assert saved["user_black_list"] == []
