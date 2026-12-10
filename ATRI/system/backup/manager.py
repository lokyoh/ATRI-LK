import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ATRI.log import log

BACKUP_PREFIX = "atri-backup-"

MANIFEST_NAME = "manifest.json"
"""备份根目录的清单：版本、文件列表与校验和。"""

MANIFEST_VERSION = 1

SCHEMA_VERSION = 1
"""备份内容的布局版本；数据结构变更时递增。"""


@dataclass(frozen=True)
class BackupCheck:
    """一次备份可恢复性检查的结果。"""

    ok: bool
    manifest: dict | None = None
    problem: str = ""


DEFAULT_DIRECTORIES = ["data"]

DEFAULT_TARGET_DIR = "data/backups"

DEFAULT_DB_DIR = "data/sql"

DEFAULT_TEMP_DIR = "data/temp"

SENSITIVE_DIRS = ("data/webui", "data/logs")
"""不进备份的目录：两者都含可直接使用的凭据/隐私（token.json、LLM 输入输出）。"""

DB_SUFFIXES = (".db", ".sqlite3")
"""ATRI.utils.sqlite 写的是 ``data/sql/<name>.db``，早先只认 ``.sqlite3`` 等于没备。"""


class BackupManager:
    """按配置把目录与数据库打包成 zip。"""

    def __init__(
        self,
        base_dir: Path | str | None = None,
        *,
        directories: list[str] | None = None,
        target_dir: str = DEFAULT_TARGET_DIR,
        keep: int = 7,
        include_db: bool = True,
        db_dir: str = DEFAULT_DB_DIR,
        temp_dir: str = DEFAULT_TEMP_DIR,
    ) -> None:
        self.base_dir = Path(base_dir or ".").resolve()
        self.directories = list(directories or DEFAULT_DIRECTORIES)
        self.target_dir = self._absolute(target_dir)
        self.keep = int(keep)
        self.include_db = bool(include_db)
        self.db_dir = self._absolute(db_dir)
        self.temp_dir = self._absolute(temp_dir)
        self.sensitive_dirs = [self._absolute(path) for path in SENSITIVE_DIRS]

    def _absolute(self, path: str | Path) -> Path:
        candidate = Path(path)
        if candidate.is_absolute():
            return candidate.resolve()
        return (self.base_dir / candidate).resolve()

    def list_backups(self) -> list[Path]:
        """已有的备份，按文件名（即时间）从旧到新。"""
        if not self.target_dir.is_dir():
            return []
        return sorted(
            (
                path
                for path in self.target_dir.glob(f"{BACKUP_PREFIX}*.zip")
                if path.is_file()
            ),
            key=lambda path: path.name,
        )

    @staticmethod
    def read_manifest(path: Path | str) -> dict | None:
        """读备份根目录的清单；旧备份或坏文件返回 None。"""
        try:
            with zipfile.ZipFile(Path(path)) as archive:
                if MANIFEST_NAME not in archive.namelist():
                    return None
                payload = json.loads(archive.read(MANIFEST_NAME))
        except (OSError, ValueError, zipfile.BadZipFile):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _member_digest(archive: zipfile.ZipFile, name: str) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        with archive.open(name) as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
        return size, digest.hexdigest()

    def verify_backup(self, path: Path | str) -> BackupCheck:
        """按 manifest 校验内容；旧备份没有清单时按「可用但未校验」处理。"""
        try:
            with zipfile.ZipFile(Path(path)) as archive:
                names = set(archive.namelist())
                if MANIFEST_NAME not in names:
                    return BackupCheck(True, None, "旧备份没有 manifest，内容未经校验")
                manifest = json.loads(archive.read(MANIFEST_NAME))
                listed = {
                    item["path"]: item
                    for item in (manifest.get("files") or [])
                    if isinstance(item, dict) and item.get("path")
                }
                extra = names - set(listed) - {MANIFEST_NAME}
                if extra:
                    return BackupCheck(
                        False, manifest, f"清单外的文件：{sorted(extra)[:3]}"
                    )
                for name, entry in listed.items():
                    if name not in names:
                        return BackupCheck(False, manifest, f"清单里的文件缺失：{name}")
                    size, digest = self._member_digest(archive, name)
                    if size != entry.get("size") or digest != entry.get("sha256"):
                        return BackupCheck(False, manifest, f"校验和不符：{name}")
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
            return BackupCheck(False, None, f"读取备份失败：{exc}")
        return BackupCheck(True, manifest)

    async def create_backup(self) -> Path:
        """创建一份备份，返回 zip 路径。"""
        return await asyncio.to_thread(self._create_backup)

    def _create_backup(self) -> Path:
        from ATRI.utils.datetime import now

        self.target_dir.mkdir(parents=True, exist_ok=True)
        stamp = now().strftime("%Y%m%d-%H%M%S")
        final = self.target_dir / f"{BACKUP_PREFIX}{stamp}.zip"
        suffix = 1
        while final.exists():
            final = self.target_dir / f"{BACKUP_PREFIX}{stamp}-{suffix}.zip"
            suffix += 1

        staging = Path(tempfile.mkdtemp(prefix="atri-backup-"))
        try:
            if self.include_db:
                self._snapshot_databases(staging)
            self._copy_directories(staging)
            self._zip(staging, final)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        self._rotate()
        return final

    def _snapshot_databases(self, staging: Path) -> None:
        if not self.db_dir.is_dir():
            return
        sources = sorted(
            path for suffix in DB_SUFFIXES for path in self.db_dir.glob(f"*{suffix}")
        )
        for source in sources:
            if not source.is_relative_to(self.base_dir):
                log.warning(f"数据库不在项目目录内，跳过：{source}")
                continue
            target = staging / source.relative_to(self.base_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with (
                    sqlite3.connect(
                        f"file:{source.as_posix()}?mode=ro", uri=True
                    ) as src,
                    sqlite3.connect(target) as dst,
                ):
                    src.backup(dst)
            except sqlite3.Error as e:
                log.warning(f"备份数据库 {source.name} 失败：{e}")

    def _excluded(self, path: Path) -> bool:
        resolved = path.resolve()
        blocked = (self.target_dir, self.temp_dir, self.db_dir, *self.sensitive_dirs)
        return any(
            resolved == item or resolved.is_relative_to(item) for item in blocked
        )

    def _copy_directories(self, staging: Path) -> None:
        for raw in self.directories:
            root = self._absolute(raw)
            if not root.is_dir():
                log.warning(f"备份目录不存在，跳过：{root}")
                continue
            if self._excluded(root):
                continue
            for item in root.rglob("*"):
                if not item.is_file() or self._excluded(item):
                    continue
                if not item.is_relative_to(self.base_dir):
                    log.warning(f"文件不在项目目录内，跳过：{item}")
                    continue
                target = staging / item.relative_to(self.base_dir)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(item, target)
                except OSError as e:
                    log.warning(f"备份文件 {item} 失败：{e}")

    @staticmethod
    def _digest(path: Path) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
        return size, digest.hexdigest()

    def _manifest(self, staging: Path) -> dict:
        from ATRI import __sub_version__, __version__
        from ATRI.utils.datetime import now

        files = []
        for item in sorted(staging.rglob("*")):
            if not item.is_file():
                continue
            size, digest = self._digest(item)
            files.append(
                {
                    "path": item.relative_to(staging).as_posix(),
                    "size": size,
                    "sha256": digest,
                }
            )
        return {
            "manifest_version": MANIFEST_VERSION,
            "schema_version": SCHEMA_VERSION,
            "atri_version": f"{__version__} {__sub_version__}".strip(),
            "created_at": now().isoformat(timespec="seconds"),
            "file_count": len(files),
            "files": files,
        }

    def _zip(self, staging: Path, final: Path) -> None:
        try:
            manifest = json.dumps(self._manifest(staging), ensure_ascii=False, indent=2)
        except Exception as exc:
            # 清单是附加信息：生成失败不能把整份备份废掉。
            log.warning(f"生成备份清单失败，本次不带 manifest：{exc}")
            manifest = None
        # tmp 带随机后缀：同一秒内两次备份不会写同一个临时文件
        tmp = final.with_suffix(f"{final.suffix}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
                if manifest is not None:
                    archive.writestr(MANIFEST_NAME, manifest)
                for item in sorted(staging.rglob("*")):
                    if item.is_file():
                        archive.write(item, item.relative_to(staging).as_posix())
            os.replace(tmp, final)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def _rotate(self) -> None:
        if self.keep <= 0:
            return
        backups = self.list_backups()
        for old in backups[: max(0, len(backups) - self.keep)]:
            try:
                old.unlink()
                log.info(f"已删除旧备份：{old.name}")
            except OSError as e:
                log.warning(f"删除旧备份 {old.name} 失败：{e}")
