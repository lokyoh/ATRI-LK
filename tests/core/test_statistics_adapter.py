"""阶段 6：统计后处理去 OneBot 绑定。

统计层要同时吃 OneBot v11 与 QQ 官方事件：取群号、取纯文本、识别 poke
和发送失败都不能再直接 `isinstance` OneBot 类型；`ignore_statistics` 的
服务也不该再计数。
"""

from types import SimpleNamespace

import pytest

from ATRI.bot.statistics import (
    adapter,
    add_message,
    add_server_statistic,
    manual_add_server_statistic,
    service_ignores_statistics,
)


class _Event:
    """鸭子类型的事件：只实现统计层用到的接口。"""

    def __init__(self, **attrs):
        self.__dict__.update(attrs)

    def get_plaintext(self):
        raise ValueError("no message")

    def get_event_description(self):
        return "description"


class _Bot:
    self_id = "10000"


@pytest.fixture(autouse=True)
def clean_temp_list(monkeypatch):
    monkeypatch.setattr("ATRI.bot.statistics.TEMP_LIST", [])


# ------------------------------------------------------------ 标识与文本


def test_get_group_id_prefers_group_id():
    event = _Event(group_id=123, group_openid="openid", channel_id="channel")

    assert adapter.get_group_id(event) == "123"


def test_get_group_id_falls_back_to_group_openid():
    assert adapter.get_group_id(_Event(group_openid="openid")) == "openid"


def test_get_group_id_falls_back_to_channel_id():
    assert adapter.get_group_id(_Event(channel_id="channel")) == "channel"


def test_get_group_id_private_or_empty():
    assert adapter.get_group_id(_Event()) is None
    assert adapter.get_group_id(_Event(group_id="", group_openid=None)) is None


def test_get_plain_text_uses_plaintext():
    event = _Event()
    event.get_plaintext = lambda: "你好"

    assert adapter.get_plain_text(event) == "你好"


def test_get_plain_text_falls_back_to_description():
    assert adapter.get_plain_text(_Event()) == "description"


def test_get_plain_text_handles_none():
    event = _Event()
    event.get_plaintext = lambda: None

    assert adapter.get_plain_text(event) == ""


def test_get_plain_text_truncates():
    event = _Event()
    event.get_plaintext = lambda: "字" * 600

    assert len(adapter.get_plain_text(event)) == adapter.PLAIN_TEXT_LIMIT


# ------------------------------------------------------------ 事件/异常识别


def test_is_poke_only_matches_onebot_poke():
    from nonebot.adapters.onebot.v11 import PokeNotifyEvent

    poke = PokeNotifyEvent.model_construct(
        time=0,
        self_id=10000,
        post_type="notice",
        notice_type="notify",
        sub_type="poke",
        user_id=1,
        target_id=10000,
    )

    assert adapter.is_poke(poke) is True
    assert adapter.is_poke(_Event()) is False


def test_is_action_failed_matches_base_and_name():
    from nonebot.exception import ActionFailed as NoneBotActionFailed

    adapter_action_failed = type("ActionFailed", (Exception,), {})

    assert adapter.is_action_failed(NoneBotActionFailed("onebot")) is True
    assert adapter.is_action_failed(adapter_action_failed()) is True
    assert adapter.is_action_failed(ValueError("x")) is False


# ------------------------------------------------------------ ignore_statistics


def test_service_ignores_statistics_for_unknown_service():
    assert service_ignores_statistics("__phase6_not_a_service__") is False
    assert service_ignores_statistics("") is False
    assert service_ignores_statistics(None) is False


def test_service_ignores_statistics_reads_config(monkeypatch):
    class _Tools:
        def __init__(self, service):
            self.service = service

        def load_service_config(self):
            return SimpleNamespace(ignore_statistics=self.service == "静音服务")

    monkeypatch.setattr("ATRI.bot.statistics.ServiceTools", _Tools)

    assert service_ignores_statistics("静音服务") is True
    assert service_ignores_statistics("普通服务") is False


def test_service_ignores_statistics_survives_read_error(monkeypatch):
    class _Tools:
        def __init__(self, service):
            pass

        def load_service_config(self):
            raise OSError("坏了")

    monkeypatch.setattr("ATRI.bot.statistics.ServiceTools", _Tools)

    assert service_ignores_statistics("坏服务") is False


# ------------------------------------------------------------ 消息计数


async def test_add_message_counts_qq_group_event(monkeypatch):
    created = []

    async def fake_create(**kwargs):
        created.append(kwargs)

    monkeypatch.setattr(
        "ATRI.bot.statistics.MessageStatistics",
        SimpleNamespace(create=fake_create),
    )
    event = _Event(
        group_openid="qq-group",
        get_user_id=lambda: "qq-user",
        get_plaintext=lambda: "在吗",
        get_type=lambda: "message",
    )

    await add_message(_Bot(), event)

    assert created == [
        {
            "bot_id": "10000",
            "user_id": "qq-user",
            "group_id": "qq-group",
            "message_type": "message",
            "content": "在吗",
        }
    ]


async def test_add_message_counts_onebot_group_event(monkeypatch):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

    created = []

    async def fake_create(**kwargs):
        created.append(kwargs)

    monkeypatch.setattr(
        "ATRI.bot.statistics.MessageStatistics",
        SimpleNamespace(create=fake_create),
    )
    event = GroupMessageEvent.model_construct(
        time=0,
        self_id=10000,
        post_type="message",
        sub_type="normal",
        user_id=1,
        message_type="group",
        message_id=1,
        message=Message("在吗"),
        original_message=Message("在吗"),
        raw_message="在吗",
        font=0,
        group_id=42,
        to_me=False,
    )

    await add_message(_Bot(), event)

    assert created[0]["group_id"] == "42"
    assert created[0]["message_type"] == "message"
    assert created[0]["content"] == "在吗"


async def test_add_message_skips_non_poke_notice(monkeypatch):
    async def fake_create(**kwargs):
        raise AssertionError("notice 不应计数")

    monkeypatch.setattr(
        "ATRI.bot.statistics.MessageStatistics",
        SimpleNamespace(create=fake_create),
    )
    event = _Event(get_type=lambda: "notice")

    await add_message(_Bot(), event)


async def test_add_message_counts_poke(monkeypatch):
    from nonebot.adapters.onebot.v11 import PokeNotifyEvent

    created = []

    async def fake_create(**kwargs):
        created.append(kwargs)

    monkeypatch.setattr(
        "ATRI.bot.statistics.MessageStatistics",
        SimpleNamespace(create=fake_create),
    )
    event = PokeNotifyEvent.model_construct(
        time=0,
        self_id=10000,
        post_type="notice",
        notice_type="notify",
        sub_type="poke",
        user_id=1,
        target_id=10000,
        group_id=42,
    )

    await add_message(_Bot(), event)

    assert created[0]["message_type"] == "poke"
    assert created[0]["group_id"] == "42"
    assert created[0]["content"] == "1 poke 10000 from 42"


# ------------------------------------------------------------ 服务计数


def _matcher(**kwargs):
    params = {"type": "message", "block": True, "module_name": "some.module"}
    params.update(kwargs)
    return SimpleNamespace(**params)


def test_add_server_statistic_skips_ignored_service(monkeypatch):
    monkeypatch.setattr(
        "ATRI.bot.statistics.service_ignores_statistics", lambda service: True
    )
    event = _Event(get_user_id=lambda: "user", group_id=42)

    add_server_statistic(_Bot(), event, _matcher(service_name="静音服务"))

    import ATRI.bot.statistics as statistics

    assert statistics.TEMP_LIST == []


def test_add_server_statistic_uses_group_id(monkeypatch):
    monkeypatch.setattr(
        "ATRI.bot.statistics.service_ignores_statistics", lambda service: False
    )
    event = _Event(get_user_id=lambda: "user", group_openid="qq-group")

    add_server_statistic(_Bot(), event, _matcher(service_name="帮助"))

    import ATRI.bot.statistics as statistics

    record = statistics.TEMP_LIST[0]
    assert record.service_id == "帮助"
    assert record.target_id == "qq-group"
    assert record.target_type == "group"
    assert record.call_type == "message"


def test_add_server_statistic_falls_back_to_module_name(monkeypatch):
    monkeypatch.setattr(
        "ATRI.bot.statistics.service_ignores_statistics", lambda service: False
    )
    event = _Event(get_user_id=lambda: "user")

    add_server_statistic(_Bot(), event, _matcher())

    import ATRI.bot.statistics as statistics

    record = statistics.TEMP_LIST[0]
    assert record.service_id == "some.module"
    assert record.target_id == "user"
    assert record.target_type == "private"


def test_manual_add_server_statistic_skips_ignored_service(monkeypatch):
    monkeypatch.setattr(
        "ATRI.bot.statistics.service_ignores_statistics", lambda service: True
    )

    manual_add_server_statistic(
        bot=_Bot(),
        service="静音服务",
        call_type="send_message",
        target_id="user",
        target_type="private",
    )

    import ATRI.bot.statistics as statistics

    assert statistics.TEMP_LIST == []


# ------------------------------------------------------------ 错误提示


async def test_error_prompt_sends_for_qq_group(monkeypatch):
    import ATRI.bot.statistics as statistics

    sent = []

    class _Sender:
        self_id = "10000"

        async def send(self, event, message):
            sent.append(message)

    event = _Event(
        group_openid="phase6-qq-group",
        get_user_id=lambda: "qq-user",
        get_type=lambda: "message",
    )
    monkeypatch.setattr(statistics, "save_error", lambda prompt, content: "track001")
    monkeypatch.setattr(statistics, "add_server_statistic", lambda *a, **k: None)

    await vars(statistics)["_"](
        _Sender(), event, _matcher(service_name="帮助"), ValueError("boom")
    )

    assert sent, "QQ 官方群出错时也要把提示发出去"
    assert "出错了" in sent[0].extract_plain_text()
