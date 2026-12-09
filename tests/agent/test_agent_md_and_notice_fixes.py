"""md 文件生命周期、md_read 路径约束、服务消息条数配置。"""

import os
import time
from datetime import date, timedelta

import anyio
import pytest

from ATRI.system.agent.agent import history as mod
from ATRI.system.agent.agent.history import NoticeLogger, recent_service_messages


@pytest.fixture()
def notice(tmp_path, monkeypatch):
    logger = NoticeLogger()
    logger.path = tmp_path / "notice"
    monkeypatch.setattr(mod, "notice_logger", logger)
    monkeypatch.setattr(mod, "in_chat_whitelist", lambda _cid: True)
    return logger


# ------------------------------------------------------------ 服务消息条数


def test_notice_count_follows_config(notice, monkeypatch):
    for i in range(10):
        mod.log_service_message("123", f"第{i}条", service="签到")
    monkeypatch.setattr(mod, "_service_notice_limit", lambda: 3)
    assert len(recent_service_messages("123")) == 3


def test_notice_count_zero_disables(notice, monkeypatch):
    mod.log_service_message("123", "签到成功", service="签到")
    monkeypatch.setattr(mod, "_service_notice_limit", lambda: 0)
    assert recent_service_messages("123") == []


def test_notice_explicit_limit_wins(notice, monkeypatch):
    for i in range(10):
        mod.log_service_message("123", f"第{i}条", service="签到")
    monkeypatch.setattr(mod, "_service_notice_limit", lambda: 8)
    assert len(recent_service_messages("123", limit=2)) == 2


def test_notice_limit_config_field_exists():
    from ATRI.system.agent.config import AgentConfig

    cfg = AgentConfig("__notice_probe__", auto_save=False)
    assert isinstance(cfg.get("max_service_notices"), int)
    assert "max_service_notices" in {f["key"] for f in cfg.describe()["fields"]}


# ------------------------------------------------------------ md_read 路径


def _md_read_func():
    from ATRI.system.agent.agent import function_calling as fc

    fc.register_function_calling()
    return fc.FunctionCallingManager.function_calling["md_read"]


@pytest.fixture()
def md_env(tmp_path, monkeypatch):
    import ATRI.system.agent.agent.function_calling as fc

    base = tmp_path / "chat" / "123" / "md"
    base.mkdir(parents=True)
    (base / "ok.md").write_text("正文内容", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOPSECRET", encoding="utf-8")

    class _Plugin:
        def get_path(self):
            return tmp_path

    monkeypatch.setattr(fc, "plugin", _Plugin(), raising=False)
    monkeypatch.setattr("ATRI.system.agent.service.plugin", _Plugin(), raising=False)
    return base


def _read(func, name):
    class _Data:
        chat_id = "123"
        data = {"file": name}  # noqa: RUF012

    return anyio.run(func.call, _Data())


def test_md_read_reads_normal_file(md_env):
    assert _read(_md_read_func(), "ok.md") == "正文内容"


def test_md_read_rejects_traversal(md_env):
    func = _md_read_func()
    for bad in (
        "../../../secret.txt",
        "..\\..\\..\\secret.txt",
        "../md/../ok.md",
        "/etc/passwd",
        "",
    ):
        assert _read(func, bad) == "获取失败", bad


# ------------------------------------------------------------ md 清理


def test_cleanup_removes_stale_md_but_keeps_fresh(tmp_path):
    from ATRI.system.agent.agent.daily_task import _cleanup_chat_files

    chat = tmp_path / "chat" / "123"
    (chat / "md").mkdir(parents=True)
    old_md = chat / "md" / "1700000000.0.md"
    new_md = chat / "md" / f"{time.time()}.md"
    old_md.write_text("旧卡片", encoding="utf-8")
    new_md.write_text("新卡片", encoding="utf-8")

    stale = time.time() - 40 * 24 * 60 * 60
    os.utime(old_md, (stale, stale))

    removed = _cleanup_chat_files(tmp_path / "chat")

    assert removed == 1
    assert not old_md.exists()
    assert new_md.exists()


def test_cleanup_still_removes_old_history_json(tmp_path):
    from ATRI.system.agent.agent.daily_task import _cleanup_chat_files

    chat = tmp_path / "chat" / "123"
    chat.mkdir(parents=True)
    old_date = (date.today() - timedelta(days=40)).isoformat()
    fresh_date = date.today().isoformat()
    old_json = chat / f"{old_date}.json"
    fresh_json = chat / f"{fresh_date}.json"
    old_json.write_text("{}", encoding="utf-8")
    fresh_json.write_text("{}", encoding="utf-8")

    removed = _cleanup_chat_files(tmp_path / "chat")

    assert removed == 1
    assert not old_json.exists()
    assert fresh_json.exists()


def test_cleanup_ignores_last_summary_time(tmp_path):
    """总结时间戳文件名不是日期，不该被误删。"""
    from ATRI.system.agent.agent.daily_task import _cleanup_chat_files

    chat = tmp_path / "chat" / "123"
    chat.mkdir(parents=True)
    marker = chat / "last_summary_time"
    marker.write_text("2026-01-01", encoding="utf-8")

    assert _cleanup_chat_files(tmp_path / "chat") == 0
    assert marker.exists()
