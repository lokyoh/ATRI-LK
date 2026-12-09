"""服务消息与聊天历史分离：签到/投喂不写聊天历史，单独进 notice 流水。"""

import pytest

from ATRI.system.agent.agent import history as mod
from ATRI.system.agent.agent.history import (
    ChatHistoryManager,
    HistoryLogger,
    NoticeLogger,
    log_service_message,
    recent_service_messages,
)


@pytest.fixture()
def notice(tmp_path, monkeypatch):
    logger = NoticeLogger()
    logger.path = tmp_path / "notice"
    monkeypatch.setattr(mod, "notice_logger", logger)
    monkeypatch.setattr(mod, "in_chat_whitelist", lambda _cid: True)
    return logger


@pytest.fixture()
def chat(tmp_path, monkeypatch):
    logger = HistoryLogger()
    logger.path = tmp_path / "chat"
    logger.path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(mod, "history_logger", logger)
    ChatHistoryManager.chat_history.clear()
    return logger


def test_service_message_never_touches_chat_history(notice, chat):
    assert log_service_message("123456", "亚托莉签到成功（第3天）", service="签到")
    assert list(chat.path.rglob("*.json")) == []
    assert ChatHistoryManager.chat_history.get("123456") is None


def test_service_message_goes_to_notice(notice):
    assert log_service_message("123456", "小明投喂了苹果", service="投喂")
    rows = recent_service_messages("123456")
    assert len(rows) == 1
    assert "小明投喂了苹果" in rows[0]
    assert "[投喂]" in rows[0]


def test_recent_service_messages_only_today(notice):
    log_service_message("123456", "今天的签到", service="签到")
    stale = notice.path / "123456" / "2000-01-01.json"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(
        '{"count": 1, "chat_id": "123456", "notices": '
        '[{"service": "签到", "time": "08:00", "message": "很久以前"}]}',
        encoding="utf-8",
    )
    rows = recent_service_messages("123456")
    assert all("很久以前" not in row for row in rows)


def test_service_message_limit(notice):
    for i in range(10):
        log_service_message("123456", f"第{i}条", service="签到")
    rows = recent_service_messages("123456", limit=3)
    assert len(rows) == 3
    assert "第9条" in rows[-1]


def test_service_message_rejects_bad_chat_id(notice):
    assert not log_service_message(None, "签到成功", service="签到")
    assert not log_service_message("None", "签到成功", service="签到")
    assert not log_service_message("123456", "  ", service="签到")


def test_service_message_rejects_off_whitelist(notice, monkeypatch):
    monkeypatch.setattr(mod, "in_chat_whitelist", lambda _cid: False)
    assert not log_service_message("123456", "签到成功", service="签到")
    assert recent_service_messages("123456") == []
