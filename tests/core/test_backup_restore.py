"""备份恢复（O5）：先校验、再自动备份、失败回滚。

之前只有 manifest 与 verify，没有 restore——备份只是归档。
"""

import hashlib
import json
import sqlite3
import zipfile


def _manager(base, **kwargs):
    from ATRI.system.backup.manager import BackupManager

    params = {
        "directories": ["data"],
        "target_dir": "data/backups",
        "keep": 7,
        "include_db": True,
        "db_dir": "data/sql",
        "temp_dir": "data/temp",
    }
    params.update(kwargs)
    return BackupManager(base, **params)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _craft_backup(path, files):
    """按生产格式手搓一份带 manifest 的备份，用来构造异常样本。"""
    from ATRI.system.backup.manager import MANIFEST_NAME

    entries = []
    for name, payload in files.items():
        entries.append(
            {
                "path": name,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    manifest = {
        "manifest_version": 1,
        "schema_version": 1,
        "atri_version": "test",
        "created_at": "2026-01-01T00:00:00",
        "file_count": len(entries),
        "files": entries,
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2)
        )
        for name, payload in files.items():
            archive.writestr(name, payload)
    return path


async def test_restore_roundtrip_and_creates_rollback(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 1}')
    manager = _manager(tmp_path)
    backup = await manager.create_backup()

    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 2}')
    _write(tmp_path / "data" / "config" / "added.json", "{}")

    result = await manager.restore_backup(backup)

    assert result.ok is True, result.problem
    assert result.restored == 1
    assert result.rollback is not None and result.rollback.is_file()
    assert (tmp_path / "data" / "config" / "bot.json").read_text(
        encoding="utf-8"
    ) == '{"v": 1}'
    # 恢复是「覆盖」，不会删掉备份里没有的文件
    assert (tmp_path / "data" / "config" / "added.json").is_file()


async def test_restore_rejects_tampered_backup(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 1}')
    backup = await _manager(tmp_path).create_backup()

    with zipfile.ZipFile(backup) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["data/config/bot.json"] = b'{"v": 9}'
    with zipfile.ZipFile(backup, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)

    result = await _manager(tmp_path).restore_backup(backup)

    assert result.ok is False
    assert "校验失败" in result.problem
    assert (tmp_path / "data" / "config" / "bot.json").read_text(
        encoding="utf-8"
    ) == '{"v": 1}'


async def test_legacy_backup_needs_explicit_permission(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 1}')
    legacy = tmp_path / "legacy.zip"
    with zipfile.ZipFile(legacy, "w") as archive:
        archive.writestr("data/config/bot.json", '{"v": 0}')

    manager = _manager(tmp_path)
    refused = await manager.restore_backup(legacy)
    assert refused.ok is False
    assert "manifest" in refused.problem

    allowed = await manager.restore_backup(legacy, allow_unverified=True)
    assert allowed.ok is True, allowed.problem
    assert (tmp_path / "data" / "config" / "bot.json").read_text(
        encoding="utf-8"
    ) == '{"v": 0}'


async def test_restore_rejects_path_traversal(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", "{}")
    backup = _craft_backup(
        tmp_path / "evil.zip",
        {"data/../../escape.txt": b"pwn"},
    )

    result = await _manager(tmp_path).restore_backup(backup)

    assert result.ok is False
    assert "路径不安全" in result.problem
    assert not (tmp_path / "escape.txt").exists()


async def test_restore_rejects_files_outside_backup_roots(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", "{}")
    _write(tmp_path / "main.py", "# keep")
    backup = _craft_backup(tmp_path / "evil.zip", {"main.py": b"# pwn"})

    result = await _manager(tmp_path).restore_backup(backup)

    assert result.ok is False
    assert "路径不安全" in result.problem
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "# keep"


async def test_restoring_backup_survives_rotation(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 1}')
    manager = _manager(tmp_path, keep=1)
    await manager.create_backup()
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 2}')
    source = await manager.create_backup()

    result = await manager.restore_backup(source)

    assert result.ok is True, result.problem
    # 恢复前自动生成的那份备份会触发轮转；正在恢复的源文件不能被顺手删掉
    assert source.is_file()
    assert result.rollback is not None and result.rollback.is_file()
    assert (tmp_path / "data" / "config" / "bot.json").read_text(
        encoding="utf-8"
    ) == '{"v": 2}'


async def test_restore_replaces_open_database_in_place(tmp_path):
    """数据库连接开着也要能恢复：Windows 下 os.replace 会 PermissionError。"""
    db = tmp_path / "data" / "sql" / "probe.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE probe (v INTEGER)")
        conn.execute("INSERT INTO probe VALUES (1)")

    manager = _manager(tmp_path, keep=0)
    backup = await manager.create_backup()

    live = sqlite3.connect(db, timeout=10)
    try:
        live.execute("UPDATE probe SET v = 2")
        live.commit()

        result = await manager.restore_backup(backup)

        assert result.ok is True, result.problem
        # 连接一直没关，仍然能看到恢复后的内容
        assert live.execute("SELECT v FROM probe").fetchall() == [(1,)]
    finally:
        live.close()


async def test_restore_aborts_when_auto_backup_fails(tmp_path, monkeypatch):
    from ATRI.system.backup.manager import BackupManager

    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 1}')
    manager = _manager(tmp_path)
    backup = await manager.create_backup()
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 2}')

    def boom(self, *, protect=None):
        raise OSError("磁盘已满")

    monkeypatch.setattr(BackupManager, "_create_backup", boom)

    result = await manager.restore_backup(backup)

    assert result.ok is False
    assert "自动备份失败" in result.problem
    # 没有回滚点就一个文件都不动
    assert (tmp_path / "data" / "config" / "bot.json").read_text(
        encoding="utf-8"
    ) == '{"v": 2}'


async def test_restore_rolls_back_when_apply_fails(tmp_path, monkeypatch):
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 1}')
    manager = _manager(tmp_path)
    backup = await manager.create_backup()
    _write(tmp_path / "data" / "config" / "bot.json", '{"v": 2}')

    from ATRI.system.backup.manager import BackupManager

    original = BackupManager._apply_staging
    calls = {"n": 0}

    def flaky(self, staging):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("模拟磁盘写满")
        return original(self, staging)

    monkeypatch.setattr(BackupManager, "_apply_staging", flaky)

    result = await _manager(tmp_path).restore_backup(backup)

    assert result.ok is False
    assert "已回滚" in result.problem
    assert calls["n"] == 2
    assert (tmp_path / "data" / "config" / "bot.json").read_text(
        encoding="utf-8"
    ) == '{"v": 2}'
