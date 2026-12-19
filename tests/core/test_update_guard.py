"""O4：升级前备份与启动失败回滚。"""

import asyncio
import subprocess

from ATRI import update_guard


def _use_tmp_guard(tmp_path, monkeypatch):
    target = tmp_path / "update_rollback.json"
    monkeypatch.setattr(update_guard, "ROLLBACK_FILE", target)
    return target


def test_record_read_clear_roundtrip(tmp_path, monkeypatch):
    target = _use_tmp_guard(tmp_path, monkeypatch)

    update_guard.record_rollback(
        "abc123", "main", target="YHN-LK0-026", backup="data/backups/a.zip"
    )
    data = update_guard.read_rollback()
    assert data["previous"] == "abc123"
    assert data["branch"] == "main"
    assert data["target"] == "YHN-LK0-026"
    assert data["backup"] == "data/backups/a.zip"

    update_guard.clear_rollback()
    assert not target.exists()
    assert update_guard.read_rollback() is None


def test_record_ignores_empty_previous(tmp_path, monkeypatch):
    target = _use_tmp_guard(tmp_path, monkeypatch)
    update_guard.record_rollback("", "main")
    assert not target.exists()


def test_attempt_rollback_runs_git_and_clears_marker(tmp_path, monkeypatch):
    target = _use_tmp_guard(tmp_path, monkeypatch)
    update_guard.record_rollback("abc123", "main")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(update_guard.subprocess, "run", fake_run)

    state = update_guard.attempt_rollback()

    assert state["previous"] == "abc123"
    assert ["git", "checkout", "main"] in calls
    assert ["git", "reset", "--hard", "abc123"] in calls
    assert not target.exists()


def test_attempt_rollback_keeps_marker_on_git_failure(tmp_path, monkeypatch):
    target = _use_tmp_guard(tmp_path, monkeypatch)
    update_guard.record_rollback("abc123", "main")

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "fatal")

    monkeypatch.setattr(update_guard.subprocess, "run", fake_run)

    assert update_guard.attempt_rollback() is None
    assert target.exists()


def test_prepare_update_backup_records_rollback(monkeypatch):
    import ATRI.system.backup.manager as backup_manager
    from ATRI.system.update import data_source as ds

    class FakeManager:
        async def create_backup(self):
            from pathlib import Path

            return Path("data/backups/upgrade.zip")

    recorded = {}
    monkeypatch.setattr(backup_manager, "BackupManager", FakeManager)
    monkeypatch.setattr(
        update_guard,
        "record_rollback",
        lambda previous, branch, **kw: recorded.update(
            previous=previous, branch=branch, **kw
        ),
    )

    backup = asyncio.run(ds._prepare_update_backup("abc123", "main", "测试版"))

    from pathlib import Path

    assert Path(backup) == Path("data/backups/upgrade.zip")
    assert recorded["previous"] == "abc123"
    assert recorded["branch"] == "main"
    assert recorded["backup"] == backup


def test_prepare_update_backup_continues_when_backup_fails(monkeypatch):
    import ATRI.system.backup.manager as backup_manager
    from ATRI.system.update import data_source as ds

    class BrokenManager:
        async def create_backup(self):
            raise OSError("disk full")

    recorded = {}
    monkeypatch.setattr(backup_manager, "BackupManager", BrokenManager)
    monkeypatch.setattr(
        update_guard,
        "record_rollback",
        lambda previous, branch, **kw: recorded.update(previous=previous, **kw),
    )

    backup = asyncio.run(ds._prepare_update_backup("abc123", "main", "测试版"))

    assert backup == ""
    assert recorded["previous"] == "abc123"
