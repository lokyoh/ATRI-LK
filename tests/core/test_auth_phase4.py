"""阶段 4：恶意触发、拒绝提示与自动撤回。

覆盖：

- ``AuthSettings`` 新字段的默认值与旧文件兼容；
- 滑动窗口内触发过多时写临时封禁（``source="malicious"``）；
- ``off`` / ``blacklist`` / ``whitelist`` 三种检测范围；
- 主人与机器人自己不计入恶意触发；
- 拒绝提示的冷却与 ``ignore_prompt``；
- 自动撤回的 message_id 提取、两种适配器分支、失败不抛异常；
- ``Bot.send`` 包装只在 ``withdraw_delay > 0`` 时登记撤回。
"""

import pytest
from nonebot.exception import IgnoredException

from ATRI.auth import limit
from ATRI.auth import settings as auth_settings
from ATRI.auth.model import BanRecord
from ATRI.auth.pipeline import (
    _in_malicious_scope,
    auth_preprocessor,
    route_gate,
)
from ATRI.auth.reason import BlockReason
from ATRI.bot import withdraw
from ATRI.bot.status import BotStatus, GlobalStatus, Statu
from ATRI.bot.withdraw import (
    WithdrawManager,
    extract_message_id,
    install_bot,
    withdraw_manager,
    withdraw_message,
)
from ATRI.dir import CONFIG_DIR
from ATRI.service import Service, ServiceConfig, ServiceTools


class FakeBot:
    self_id = "10000"

    def __init__(self):
        self.sent: list[str] = []

    async def send(self, event, message, **kwargs):
        self.sent.append(message)
        return {"message_id": len(self.sent)}


class FakeMatcher:
    def __init__(self, service_name=None):
        self.service_name = service_name
        self.module_name = service_name or "probe_module"
        self.state = {}


class FakeEvent:
    def __init__(self, user_id="", group_id=""):
        self.user_id = user_id
        self.group_id = group_id


def _enable(**kwargs) -> None:
    auth_settings.save_settings(auth_settings.AuthSettings(**kwargs))


@pytest.fixture(autouse=True)
async def clean_withdraw():
    withdraw.set_delay(0.0)
    yield
    await withdraw_manager.shutdown()
    withdraw.set_delay(0.0)


@pytest.fixture
def clean_status(monkeypatch):
    monkeypatch.setattr(GlobalStatus, "status", Statu())
    monkeypatch.setattr(
        BotStatus, "get_bot_statu", classmethod(lambda cls, bot_id: Statu())
    )


@pytest.fixture
def probe_service():
    name = "__auth_phase4_probe__"
    Service(name, "phase4 probe", "0", Service.ServiceType.OTHER)
    tools = ServiceTools(name)
    try:
        yield name, tools
    finally:
        tools.del_service()
        ServiceTools.service_list.pop(name, None)
        (CONFIG_DIR / f"{name}.json").unlink(missing_ok=True)


# ------------------------------------------------------------ 设置


def test_settings_defaults(tmp_path):
    settings = auth_settings.AuthSettings()

    assert settings.deny_prompt is False
    assert settings.deny_prompt_cooldown == 5.0
    assert settings.malicious_enabled is False
    assert settings.malicious_window == 10.0
    assert settings.malicious_max == 8
    assert settings.malicious_ban_minutes == 10.0
    assert settings.malicious_mode == "blacklist"
    assert settings.malicious_services == []


def test_old_settings_file_gets_defaults(tmp_path):
    path = tmp_path / "old.json"
    path.write_text('{"enabled": true}', encoding="utf-8")

    settings = auth_settings.AuthSettings.read_from_file(path)

    assert settings.enabled is True
    assert settings.malicious_mode == "blacklist"
    assert settings.deny_prompt is False


# ------------------------------------------------------------ 恶意触发范围


def test_malicious_scope_modes():
    settings = auth_settings.AuthSettings(
        malicious_enabled=True, malicious_mode="off", malicious_services=["a"]
    )
    assert _in_malicious_scope(settings, "a") is False

    settings = auth_settings.AuthSettings(
        malicious_enabled=False, malicious_mode="blacklist"
    )
    assert _in_malicious_scope(settings, "a") is False

    settings = auth_settings.AuthSettings(
        malicious_enabled=True, malicious_mode="blacklist", malicious_services=[]
    )
    assert _in_malicious_scope(settings, "a") is True
    assert _in_malicious_scope(settings, None) is True

    settings = auth_settings.AuthSettings(
        malicious_enabled=True, malicious_mode="blacklist", malicious_services=["a"]
    )
    assert _in_malicious_scope(settings, "a") is False
    assert _in_malicious_scope(settings, "b") is True

    settings = auth_settings.AuthSettings(
        malicious_enabled=True, malicious_mode="whitelist", malicious_services=["a"]
    )
    assert _in_malicious_scope(settings, "a") is True
    assert _in_malicious_scope(settings, "b") is False
    assert _in_malicious_scope(settings, None) is False


async def test_route_gate_skips_bot_itself():
    assert route_gate(FakeEvent("10000"), FakeBot()) is False
    assert route_gate(FakeEvent("123", "456"), FakeBot()) is True


# ------------------------------------------------------------ 恶意触发封禁


async def test_malicious_ban_after_threshold(auth_db, clean_status, monkeypatch):
    _enable(
        malicious_enabled=True,
        malicious_window=10,
        malicious_max=3,
        malicious_ban_minutes=10,
    )
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    bot = FakeBot()
    for _ in range(2):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})

    with pytest.raises(IgnoredException) as exc_info:
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})

    assert BlockReason.MALICIOUS_BAN.value in str(exc_info.value)
    assert limit.malicious is not None

    record = await BanRecord.get(
        target_type="user", target_id="123", source="malicious"
    )
    assert record.reason.startswith("恶意触发")
    assert record.expires_at > 0
    assert record.operator_id == "ATRI"

    from ATRI.auth import ban

    assert ban.ban_cache.is_banned("user", "123")

    # 封禁生效后，后续事件在全局检查就被拦下
    with pytest.raises(IgnoredException) as exc_info:
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})
    assert BlockReason.USER_BANNED.value in str(exc_info.value)


async def test_malicious_counts_reset_after_ban(auth_db, clean_status, monkeypatch):
    _enable(malicious_enabled=True, malicious_window=10, malicious_max=2)
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    bot = FakeBot()
    await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})
    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})

    assert limit.malicious.push("malicious", "user", "123", 10, current=100.0) == 1


async def test_master_is_exempt(auth_db, clean_status, monkeypatch):
    from ATRI.auth import snapshot as snapshot_module

    _enable(malicious_enabled=True, malicious_window=10, malicious_max=1)
    monkeypatch.setattr(limit, "now", lambda: 100.0)
    monkeypatch.setattr(snapshot_module, "is_master_user", lambda user_id: True)

    bot = FakeBot()
    for _ in range(3):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})

    assert await BanRecord.all().count() == 0


async def test_out_of_scope_service_is_not_counted(auth_db, clean_status, monkeypatch):
    _enable(
        malicious_enabled=True,
        malicious_mode="whitelist",
        malicious_services=["跑团"],
        malicious_max=1,
    )
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    bot = FakeBot()
    for _ in range(3):
        await auth_preprocessor(
            FakeEvent("123", "456"), bot, FakeMatcher("别的服务"), {}
        )

    assert await BanRecord.all().count() == 0


# ------------------------------------------------------------ 拒绝提示


async def test_deny_prompt_has_cooldown(clean_status, monkeypatch):
    _enable(deny_prompt=True, deny_prompt_cooldown=5)
    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))
    clock = [100.0]
    monkeypatch.setattr(limit, "now", lambda: clock[0])

    bot = FakeBot()
    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})
    assert bot.sent == ["ATRI 现在不想说话..."]

    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})
    assert len(bot.sent) == 1

    clock[0] = 106.0
    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})
    assert len(bot.sent) == 2


async def test_deny_prompt_cooldown_is_per_reason(clean_status, monkeypatch):
    _enable(deny_prompt=True, deny_prompt_cooldown=60)
    monkeypatch.setattr(limit, "now", lambda: 100.0)

    bot = FakeBot()
    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))
    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})

    # 换一个原因：不受上一个原因的冷却影响
    monkeypatch.setattr(GlobalStatus, "status", Statu(group_black_list=["456"]))
    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(), {})

    assert len(bot.sent) == 2


async def test_ignore_prompt_service(probe_service, clean_status):
    name, tools = probe_service
    tools.save_service_config(ServiceConfig(enabled=False, ignore_prompt=True))
    _enable(deny_prompt=True)

    bot = FakeBot()
    with pytest.raises(IgnoredException) as exc_info:
        await auth_preprocessor(FakeEvent("123", "456"), bot, FakeMatcher(name), {})

    assert BlockReason.SERVICE_DISABLED.value in str(exc_info.value)
    assert bot.sent == []


async def test_prompt_send_failure_is_swallowed(clean_status, monkeypatch):
    class BrokenBot:
        self_id = "10000"

        async def send(self, event, message, **kwargs):
            raise RuntimeError("cannot send")

    _enable(deny_prompt=True)
    monkeypatch.setattr(GlobalStatus, "status", Statu(enable=False))

    with pytest.raises(IgnoredException):
        await auth_preprocessor(FakeEvent("123", "456"), BrokenBot(), FakeMatcher(), {})


# ------------------------------------------------------------ 自动撤回


class OneBotFake:
    self_id = "1"

    def __init__(self):
        self.deleted: list[int] = []

    async def delete_msg(self, message_id):
        self.deleted.append(message_id)


class QQGroupFake:
    self_id = "1"

    def __init__(self):
        self.deleted: list[tuple[str, str]] = []

    async def delete_group_message(self, *, group_openid, message_id):
        self.deleted.append((group_openid, message_id))


class BrokenDeleteBot:
    self_id = "1"

    async def delete_msg(self, message_id):
        raise RuntimeError("boom")


def test_extract_message_id():
    assert extract_message_id({"message_id": 12}) == "12"
    assert extract_message_id({"id": "abc"}) == "abc"
    assert extract_message_id({"message_id": 0}) == "0"
    assert extract_message_id(None) is None

    class Result:
        id = "obj-id"

    assert extract_message_id(Result()) == "obj-id"


async def test_withdraw_onebot():
    bot = OneBotFake()

    assert await withdraw_message(bot, FakeEvent(), "9") is True
    assert bot.deleted == [9]


async def test_withdraw_qq_group():
    bot = QQGroupFake()
    event = type("QQEvent", (), {"group_openid": "group-1"})()

    assert await withdraw_message(bot, event, "msg-1") is True
    assert bot.deleted == [("group-1", "msg-1")]


async def test_withdraw_unsupported_and_failure_are_safe():
    assert await withdraw_message(object(), FakeEvent(), "1") is False
    assert await withdraw_message(BrokenDeleteBot(), FakeEvent(), "1") is False


async def test_manager_runs_due_tasks():
    manager = WithdrawManager()
    bot = OneBotFake()
    try:
        manager.schedule(bot, FakeEvent(), "7", 1)
        assert manager.pending == 1

        assert await manager.run_due(current=float("inf")) == 1
        assert bot.deleted == [7]
        assert manager.pending == 0
    finally:
        await manager.shutdown()


async def test_install_bot_only_schedules_with_delay():
    bot = FakeBot()
    install_bot(bot)

    await bot.send(FakeEvent(), "hi")
    assert withdraw_manager.pending == 0

    withdraw.set_delay(20)
    await bot.send(FakeEvent(), "hi")
    assert withdraw_manager.pending == 1

    await withdraw_manager.run_due(current=float("inf"))
    assert withdraw_manager.pending == 0


async def test_install_bot_reads_delay_from_matcher_state():
    from nonebot.matcher import current_matcher

    bot = FakeBot()
    install_bot(bot)
    matcher = FakeMatcher()
    matcher.state = {withdraw.STATE_KEY: 15}
    token = current_matcher.set(matcher)
    try:
        await bot.send(FakeEvent(), "hi")
    finally:
        current_matcher.reset(token)

    assert withdraw_manager.pending == 1
    await withdraw_manager.run_due(current=float("inf"))
    assert withdraw_manager.pending == 0


async def test_install_bot_is_idempotent():
    bot = FakeBot()
    install_bot(bot)
    first = bot.send
    install_bot(bot)

    assert bot.send is first


async def test_withdraw_delay_applied_from_service(probe_service, clean_status):
    name, tools = probe_service
    tools.save_service_config(ServiceConfig(withdraw_delay=20))
    state = {}

    await auth_preprocessor(
        FakeEvent("123", "456"), FakeBot(), FakeMatcher(name), state
    )

    assert withdraw.current_delay() == 20
    assert state[withdraw.STATE_KEY] == 20


async def test_withdraw_delay_reset_for_unrelated_matcher(probe_service, clean_status):
    name, tools = probe_service
    tools.save_service_config(ServiceConfig(withdraw_delay=20))
    state = {}

    await auth_preprocessor(
        FakeEvent("123", "456"), FakeBot(), FakeMatcher(name), state
    )
    assert state[withdraw.STATE_KEY] == 20

    await auth_preprocessor(FakeEvent("123", "456"), FakeBot(), FakeMatcher(), state)

    assert withdraw.current_delay() == 0
    assert state[withdraw.STATE_KEY] == 0
