"""备份内容与鉴权接线的回归。

两条问题各钉一个用例：
* 备份只认 ``*.sqlite3``，而 ``ATRI.utils.sqlite`` 写的是 ``data/sql/*.db``
  —— 记忆、用户、atri 三套库根本没进备份；
* ``data/webui/token.json`` 里是最多 5 个明文有效 JWT，被打进 zip 就等于
  送人一张登录凭据。
"""

import sqlite3
import zipfile

from ATRI.scheduler import SchedulerController
from ATRI.service import ServiceTools


def _write(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE probe (value TEXT)")
        conn.execute("INSERT INTO probe VALUES ('hello')")
    return path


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


async def _backup(base, **kwargs):
    return await _manager(base, **kwargs).create_backup()


def _names(zip_path):
    with zipfile.ZipFile(zip_path) as archive:
        return set(archive.namelist())


# ------------------------------------------------------------ 内容


async def test_backup_contains_config_and_db_snapshot(tmp_path):
    from ATRI.system.backup.manager import BACKUP_PREFIX

    _write(tmp_path / "data" / "config" / "bot.json", '{"nickname": "亚托莉"}')
    _make_db(tmp_path / "data" / "sql" / "probe.db")

    zip_path = await _backup(tmp_path)

    assert zip_path.is_file()
    assert zip_path.name.startswith(BACKUP_PREFIX)
    assert zip_path.parent == (tmp_path / "data" / "backups").resolve()
    names = _names(zip_path)
    assert "data/config/bot.json" in names
    assert "data/sql/probe.db" in names

    with zipfile.ZipFile(zip_path) as archive:
        snapshot = tmp_path / "restored.db"
        snapshot.write_bytes(archive.read("data/sql/probe.db"))
    with sqlite3.connect(snapshot) as conn:
        assert conn.execute("SELECT value FROM probe").fetchone() == ("hello",)


async def test_backup_snapshots_both_db_suffixes(tmp_path):
    _make_db(tmp_path / "data" / "sql" / "agent.db")
    _make_db(tmp_path / "data" / "sql" / "legacy.sqlite3")

    names = _names(await _backup(tmp_path))

    assert "data/sql/agent.db" in names
    assert "data/sql/legacy.sqlite3" in names


async def test_backup_skips_credentials_and_logs(tmp_path):
    """token.json 是明文凭据、logs 含 LLM 输入输出，都不该进备份。"""
    _write(tmp_path / "data" / "webui" / "token.json", '{"token": ["leak"]}')
    _write(tmp_path / "data" / "logs" / "info" / "20260101-00.log", "line")
    _write(tmp_path / "data" / "config" / "keep.json")

    names = _names(await _backup(tmp_path))

    assert "data/config/keep.json" in names
    assert not any(name.startswith("data/webui/") for name in names)
    assert not any(name.startswith("data/logs/") for name in names)


async def test_manifest_failure_still_produces_backup(tmp_path, monkeypatch):
    """清单是附加信息：生成失败不能把整份备份废掉。"""
    from ATRI.system.backup.manager import MANIFEST_NAME, BackupManager

    _write(tmp_path / "data" / "config" / "bot.json", "{}")

    def boom(self, staging):
        raise OSError("清单生成失败")

    monkeypatch.setattr(BackupManager, "_manifest", boom)
    zip_path = await _backup(tmp_path)

    assert zip_path.is_file()
    assert MANIFEST_NAME not in _names(zip_path)
    assert "data/config/bot.json" in _names(zip_path)


async def test_backup_skips_temp_and_target_dirs(tmp_path):
    _write(tmp_path / "data" / "config" / "keep.json")
    _write(tmp_path / "data" / "temp" / "scratch.txt")
    _write(tmp_path / "data" / "backups" / "old.zip")

    zip_path = await _backup(tmp_path)

    names = _names(zip_path)
    assert "data/config/keep.json" in names
    assert not any(name.startswith("data/temp/") for name in names)
    assert not any(name.startswith("data/backups/") for name in names)


async def test_include_db_false_leaves_databases_out(tmp_path):
    _write(tmp_path / "data" / "config" / "keep.json")
    _make_db(tmp_path / "data" / "sql" / "probe.db")

    zip_path = await _backup(tmp_path, include_db=False)

    names = _names(zip_path)
    assert "data/config/keep.json" in names
    assert not any(name.startswith("data/sql/") for name in names)


async def test_missing_directory_is_skipped(tmp_path):
    from ATRI.system.backup.manager import MANIFEST_NAME

    zip_path = await _backup(tmp_path, directories=["no-such-dir"])

    assert zip_path.is_file()
    assert _names(zip_path) == {MANIFEST_NAME}


async def test_backup_writes_manifest(tmp_path):
    import hashlib
    import json

    from ATRI.system.backup.manager import MANIFEST_NAME

    _write(tmp_path / "data" / "config" / "bot.json", '{"nickname": "亚托莉"}')
    _write(tmp_path / "data" / "config" / "empty.txt", "")
    _make_db(tmp_path / "data" / "sql" / "probe.db")

    zip_path = await _backup(tmp_path)

    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read(MANIFEST_NAME))
        payload = archive.read("data/config/bot.json")

    listed = {item["path"]: item for item in manifest["files"]}
    assert set(listed) == names - {MANIFEST_NAME}
    assert MANIFEST_NAME not in listed

    entry = listed["data/config/bot.json"]
    assert entry["size"] == len(payload)
    assert entry["sha256"] == hashlib.sha256(payload).hexdigest()
    assert listed["data/config/empty.txt"]["size"] == 0

    assert manifest["file_count"] == len(listed)
    assert manifest["manifest_version"] == 1
    assert manifest["schema_version"] >= 1
    assert manifest["atri_version"]
    assert "T" in manifest["created_at"]


# ------------------------------------------------------------ 校验


async def test_verify_backup_passes_on_fresh(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", "{}")

    zip_path = await _backup(tmp_path)
    manager = _manager(tmp_path)

    check = manager.verify_backup(zip_path)
    assert check.ok is True
    assert check.manifest["file_count"] == 1
    assert check.problem == ""
    assert manager.read_manifest(zip_path)["file_count"] == 1


async def test_verify_backup_detects_tampering(tmp_path):
    from ATRI.system.backup.manager import MANIFEST_NAME

    _write(tmp_path / "data" / "config" / "bot.json", "{}")
    zip_path = await _backup(tmp_path)

    with zipfile.ZipFile(zip_path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["data/config/bot.json"] = b'{"hacked": true}'
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    assert MANIFEST_NAME in members

    check = _manager(tmp_path).verify_backup(zip_path)
    assert check.ok is False
    assert "校验和不符" in check.problem


async def test_verify_backup_flags_extra_member(tmp_path):
    _write(tmp_path / "data" / "config" / "bot.json", "{}")
    zip_path = await _backup(tmp_path)

    with zipfile.ZipFile(zip_path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["data/config/evil.json"] = b"{}"
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)

    check = _manager(tmp_path).verify_backup(zip_path)
    assert check.ok is False
    assert "清单外" in check.problem


async def test_verify_backup_allows_legacy_without_manifest(tmp_path):
    legacy = tmp_path / "legacy.zip"
    with zipfile.ZipFile(legacy, "w") as archive:
        archive.writestr("data/config/bot.json", "{}")

    manager = _manager(tmp_path)
    check = manager.verify_backup(legacy)

    assert check.ok is True
    assert check.manifest is None
    assert "manifest" in check.problem
    assert manager.read_manifest(legacy) is None


# ------------------------------------------------------------ 轮转


async def test_rotation_keeps_newest(tmp_path):
    from ATRI.system.backup.manager import BACKUP_PREFIX

    target = tmp_path / "data" / "backups"
    target.mkdir(parents=True)
    for day in ("01", "02", "03"):
        (target / f"{BACKUP_PREFIX}202401{day}-000000.zip").write_bytes(b"old")

    zip_path = await _backup(tmp_path, keep=2)

    backups = _manager(tmp_path, keep=2).list_backups()
    assert len(backups) == 2
    assert backups[-1] == zip_path
    assert not (target / f"{BACKUP_PREFIX}20240101-000000.zip").exists()


async def test_same_second_backups_are_ordered_and_all_kept(tmp_path):
    manager = _manager(tmp_path, keep=2)

    first = await manager.create_backup()
    second = await manager.create_backup()

    backups = manager.list_backups()
    # 名字顺序就是创建顺序：同一秒内不能靠「删掉重名再复用」来生成名字
    assert backups == sorted(backups)
    assert backups[-1] == second
    assert first.is_file() and second.is_file()


async def test_keep_zero_disables_rotation(tmp_path):
    from ATRI.system.backup.manager import BACKUP_PREFIX

    target = tmp_path / "data" / "backups"
    target.mkdir(parents=True)
    old = target / f"{BACKUP_PREFIX}20240101-000000.zip"
    old.write_bytes(b"old")

    await _backup(tmp_path, keep=0)

    assert old.exists()
    assert len(_manager(tmp_path, keep=0).list_backups()) == 2


def test_list_backups_is_sorted_and_ignores_other_files(tmp_path):
    from ATRI.system.backup.manager import BACKUP_PREFIX

    target = tmp_path / "data" / "backups"
    target.mkdir(parents=True)
    (target / f"{BACKUP_PREFIX}20240102-000000.zip").write_bytes(b"b")
    (target / f"{BACKUP_PREFIX}20240101-000000.zip").write_bytes(b"a")
    (target / "notes.txt").write_text("nope", encoding="utf-8")

    names = [path.name for path in _manager(tmp_path).list_backups()]

    assert names == [
        f"{BACKUP_PREFIX}20240101-000000.zip",
        f"{BACKUP_PREFIX}20240102-000000.zip",
    ]


def test_list_backups_without_target_dir(tmp_path):
    assert _manager(tmp_path).list_backups() == []


# ------------------------------------------------------------ 服务注册


def test_backup_service_registered():
    import nonebot

    from ATRI.system.backup import backup_config, plugin

    info = plugin.get_info()

    assert "ATRI.system.backup" in {
        loaded.module_name for loaded in nonebot.get_loaded_plugins()
    }
    assert plugin.service == "备份"
    assert info.allow_switch is False
    assert info.permission == "Master"
    assert "备份" in ServiceTools.builtin_plugins
    assert {"备份", "备份列表"} <= set(info.cmd_list or {})

    if backup_config.get("enabled"):
        assert SchedulerController("备份").has_job("自动备份")
