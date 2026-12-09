"""阶段 2：服务运行时策略。

覆盖：

- ``ServiceConfig`` 新字段的默认值与旧 JSON 兼容；
- 链式 API 只补缺失键，不覆盖用户配置；
- 冷却（cd）、计次（max_count / limit_window / limit_scope）；
- 会话类型（block_type）与父服务（parent）；
- 并发槽位（concurrency）与流水线接入；
- WebUI 合并保存不会冲掉新字段。
"""

import asyncio
import json

import pytest
from nonebot.exception import IgnoredException

from ATRI.auth import limit, policy
from ATRI.auth.reason import BlockReason
from ATRI.auth.snapshot import AuthSnapshot
from ATRI.dir import CONFIG_DIR
from ATRI.service import (
    Service,
    ServiceConfig,
    ServiceTools,
    _invalidate_service_config,
)


class FakeBot:
    self_id = "10000"


class FakeMatcher:
    def __init__(self, service_name):
        self.service_name = service_name
        self.module_name = service_name


class FakeEvent:
    def __init__(self, user_id="", group_id=""):
        self.user_id = user_id
        self.group_id = group_id


def _snapshot(name, user_id="123", group_id="456"):
    return AuthSnapshot(
        bot_id="10000",
        platform="test",
        user_id=user_id,
        group_id=group_id,
        is_master=False,
        service=name,
        matcher_label=name,
    )


@pytest.fixture
def clean_status(monkeypatch):
    from ATRI.bot.status import BotStatus, GlobalStatus, Statu

    monkeypatch.setattr(GlobalStatus, "status", Statu())
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )


@pytest.fixture
def probe_service():
    name = "__auth_phase2_probe__"
    service = Service(name, "phase2 probe", "0", Service.ServiceType.OTHER)
    tools = ServiceTools(name)
    try:
        yield name, service, tools
    finally:
        tools.del_service()
        ServiceTools.service_list.pop(name, None)
        (CONFIG_DIR / f"{name}.json").unlink(missing_ok=True)


def _write_raw(name: str, data: dict) -> None:
    (CONFIG_DIR / f"{name}.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    _invalidate_service_config(name)


# ------------------------------------------------------------ 兼容与链式 API


def test_old_json_loads_with_defaults(probe_service):
    name, _, tools = probe_service
    _write_raw(name, {"enabled": True})

    config = tools.load_service_config()

    assert config.enabled is True
    assert config.cd == 0.0
    assert config.max_count == 0
    assert config.limit_window == 0.0
    assert config.limit_scope == "user"
    assert config.block_type == []
    assert config.parent is None
    assert config.ignore_statistics is False
    assert config.withdraw_delay == 0.0
    assert config.concurrency == 0


def test_chain_api_fills_missing_keys(probe_service):
    name, service, tools = probe_service

    service.cd(10).limit(3, 60, "group").block_type("private").withdraw(5)
    service.ignore_statistics()

    config = tools.load_service_config()
    assert config.cd == 10
    assert config.max_count == 3
    assert config.limit_window == 60
    assert config.limit_scope == "group"
    assert config.block_type == ["private"]
    assert config.withdraw_delay == 5
    assert config.ignore_statistics is True

    raw = json.loads((CONFIG_DIR / f"{name}.json").read_text(encoding="utf-8"))
    assert raw["cd"] == 10
    assert raw["block_type"] == ["private"]


def test_chain_api_does_not_override_user_config(probe_service):
    name, service, tools = probe_service
    tools.save_service_config(ServiceConfig(cd=99))

    service.cd(10)

    assert tools.load_service_config().cd == 99


# ------------------------------------------------------------ 冷却与计次


def test_cd_blocks_second_call(probe_service, clean_status, monkeypatch):
    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(cd=10))
    clock = [100.0]
    monkeypatch.setattr(limit, "now", lambda: clock[0])

    assert policy.evaluate(_snapshot(name)).decision is policy.Decision.ALLOW

    blocked = policy.evaluate(_snapshot(name))
    assert blocked.denied
    assert blocked.reason is BlockReason.SERVICE_CD

    clock[0] = 111.0
    assert policy.evaluate(_snapshot(name)).decision is policy.Decision.ALLOW


def test_limit_window_blocks_fourth_call(probe_service, clean_status, monkeypatch):
    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(max_count=3, limit_window=60))
    clock = [100.0]
    monkeypatch.setattr(limit, "now", lambda: clock[0])

    for _ in range(3):
        assert policy.evaluate(_snapshot(name)).decision is policy.Decision.ALLOW

    blocked = policy.evaluate(_snapshot(name))
    assert blocked.reason is BlockReason.SERVICE_LIMIT

    clock[0] = 161.0
    assert policy.evaluate(_snapshot(name)).decision is policy.Decision.ALLOW


def test_limit_scope_group(probe_service, clean_status, monkeypatch):
    name, _, tools = probe_service
    tools.save_service_config(
        ServiceConfig(max_count=1, limit_window=60, limit_scope="group")
    )
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    assert (
        policy.evaluate(_snapshot(name, "111", "456")).decision is policy.Decision.ALLOW
    )
    blocked = policy.evaluate(_snapshot(name, "222", "456"))
    assert blocked.reason is BlockReason.SERVICE_LIMIT
    # 换一个群就互不影响
    assert (
        policy.evaluate(_snapshot(name, "222", "789")).decision is policy.Decision.ALLOW
    )


def test_limit_scope_user(probe_service, clean_status, monkeypatch):
    name, _, tools = probe_service
    tools.save_service_config(
        ServiceConfig(max_count=1, limit_window=60, limit_scope="user")
    )
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    assert (
        policy.evaluate(_snapshot(name, "111", "456")).decision is policy.Decision.ALLOW
    )
    blocked = policy.evaluate(_snapshot(name, "111", "789"))
    assert blocked.reason is BlockReason.SERVICE_LIMIT
    assert (
        policy.evaluate(_snapshot(name, "222", "456")).decision is policy.Decision.ALLOW
    )


def test_consume_false_does_not_count(probe_service, clean_status, monkeypatch):
    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(max_count=1, limit_window=60))
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    assert policy.evaluate(_snapshot(name)).decision is policy.Decision.ALLOW
    # 同一条事件的第二个 matcher：跳过计次，也不因冷却/计次被拦
    assert (
        policy.evaluate(_snapshot(name), consume=False).decision
        is policy.Decision.ALLOW
    )
    blocked = policy.evaluate(_snapshot(name))
    assert blocked.reason is BlockReason.SERVICE_LIMIT


# ------------------------------------------------------------ 会话类型与父服务


def test_block_type_private(probe_service):
    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(block_type=["private"]))

    assert tools.check_service("123", "") is BlockReason.SERVICE_BLOCKED_TYPE
    assert tools.check_service("123", "456") is None


def test_block_type_group(probe_service):
    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(block_type=["group"]))

    assert tools.check_service("123", "456") is BlockReason.SERVICE_BLOCKED_TYPE
    assert tools.check_service("123", "") is None


def test_parent_disabled_blocks_child(probe_service, clean_status):
    name, service, tools = probe_service
    parent_name = "__auth_phase2_parent__"
    Service(parent_name, "parent probe", "0", Service.ServiceType.OTHER)
    parent_tools = ServiceTools(parent_name)
    try:
        parent_tools.save_service_config(ServiceConfig(enabled=False))
        tools.save_service_config(ServiceConfig(parent=parent_name))

        assert tools.check_service("123", "456") is BlockReason.SERVICE_PARENT_DISABLED
        assert policy.evaluate(_snapshot(name)).reason is (
            BlockReason.SERVICE_PARENT_DISABLED
        )

        parent_tools.save_service_config(ServiceConfig(enabled=True))
        assert tools.check_service("123", "456") is None
    finally:
        parent_tools.del_service()
        ServiceTools.service_list.pop(parent_name, None)
        (CONFIG_DIR / f"{parent_name}.json").unlink(missing_ok=True)


def test_parent_cycle_is_safe(probe_service):
    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(parent=name))

    assert tools.check_service("123", "456") is None


# ------------------------------------------------------------ 并发


def test_concurrency_store():
    store = limit.ConcurrencyStore()

    async def scenario():
        assert store.try_acquire("s", "t", 1) is True
        assert store.try_acquire("s", "t", 1) is False
        store.release("s", "t")
        assert store.try_acquire("s", "t", 1) is True

    asyncio.run(scenario())


def test_pipeline_concurrency_slot(probe_service, clean_status):
    from ATRI.auth.pipeline import auth_postprocessor, auth_preprocessor

    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(concurrency=1))

    state = {}
    asyncio.run(
        auth_preprocessor(FakeEvent("123", "456"), FakeBot(), FakeMatcher(name), state)
    )

    with pytest.raises(IgnoredException) as exc_info:
        asyncio.run(
            auth_preprocessor(FakeEvent("789", "456"), FakeBot(), FakeMatcher(name), {})
        )
    assert "service_busy" in str(exc_info.value)

    asyncio.run(auth_postprocessor(state))
    asyncio.run(
        auth_preprocessor(FakeEvent("789", "456"), FakeBot(), FakeMatcher(name), {})
    )


# ------------------------------------------------------------ WebUI 合并保存


def test_webapi_merge_keeps_policy_fields(probe_service):
    from ATRI.system.webapi.api.tabs.plugin_manage.data_source import ApiDataSource
    from ATRI.system.webapi.api.tabs.plugin_manage.model import UpdatePlugin

    name, _, tools = probe_service
    tools.save_service_config(ServiceConfig(cd=7, max_count=3, block_type=["group"]))

    asyncio.run(
        ApiDataSource.update_plugin(
            UpdatePlugin(service=name, configs={"enabled": True})
        )
    )

    config = tools.load_service_config()
    assert config.enabled is True
    assert config.cd == 7
    assert config.max_count == 3
    assert config.block_type == ["group"]
