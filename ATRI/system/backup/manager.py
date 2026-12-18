import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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


@dataclass(frozen=True)
class RestoreResult:
    """一次恢复的结果。

    ``rollback`` 是恢复前自动生成的备份：失败时用它回滚，成功时留着当后悔药。
    """

    ok: bool
    restored: int = 0
    rollback: Path | None = None
    problem: str = ""


DEFAULT_DIRECTORIES = ["data"]

DEFAULT_TARGET_DIR = "data/backups"

DEFAULT_DB_DIR = "data/sql"

DEFAULT_TEMP_DIR = "data/temp"

SENSITIVE_DIRS = ("data/webui", "data/logs")
"""不进备份的目录：两者都含可直接使用的凭据/隐私（token.json、LLM 输入输出）。"""

DB_SUFFIXES = (".db", ".sqlite3")
"""ATRI.utils.sqlite 写的是 ``data/sql/<name>.db``，早先只认 ``.sqlite3`` 等于没备。"""

_BACKUP_LOCK = threading.RLock()
"""进程内共享锁：WebAPI 每次请求都会 ``build_manager()`` 新建实例，锁必须跨实例。"""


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
        # 恢复与备份都会大面积写盘，进程内必须串行，避免两套写入交叉。
        self._lock = _BACKUP_LOCK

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

    def _create_backup(self, *, protect: Path | None = None) -> Path:
        from datetime import timedelta

        from ATRI.utils.datetime import now

        with self._lock:
            self.target_dir.mkdir(parents=True, exist_ok=True)
            # 名字必须严格递增，轮转才能按文件名判断新旧。只处理「同名已存在」
            # 不够：删掉同一秒的旧文件后，新备份（比如自动回滚点）会复用那个
            # 更「旧」的名字，被同一次轮转当成最旧的删掉。所以还要跳到已有
            # 最新名字之后。
            newest = max((path.name for path in self.list_backups()), default="")
            moment = now()
            final = self.target_dir / f"{BACKUP_PREFIX}{moment:%Y%m%d-%H%M%S}.zip"
            for _ in range(86400):
                if not final.exists() and final.name > newest:
                    break
                moment += timedelta(seconds=1)
                final = self.target_dir / f"{BACKUP_PREFIX}{moment:%Y%m%d-%H%M%S}.zip"
            else:  # pragma: no cover - 一天内同一秒建 8 万份备份才可能走到
                final = self.target_dir / f"{BACKUP_PREFIX}{uuid.uuid4().hex}.zip"

            staging = Path(tempfile.mkdtemp(prefix="atri-backup-"))
            try:
                if self.include_db:
                    self._snapshot_databases(staging)
                self._copy_directories(staging)
                self._zip(staging, final)
            finally:
                shutil.rmtree(staging, ignore_errors=True)

            self._rotate(protect)
            return final

    async def restore_backup(
        self, path: Path | str, *, allow_unverified: bool = False
    ) -> RestoreResult:
        """用一份备份覆盖当前数据；落盘前自动备份，失败回滚。

        :param allow_unverified: 旧备份没有 ``manifest.json`` 时，必须显式允许恢复。
        """
        return await asyncio.to_thread(
            self._restore_backup, path, allow_unverified=allow_unverified
        )

    def _restore_backup(
        self, path: Path | str, *, allow_unverified: bool = False
    ) -> RestoreResult:
        source = self._absolute(path)
        with self._lock:
            check = self.verify_backup(source)
            if not check.ok:
                return RestoreResult(False, problem=f"备份校验失败：{check.problem}")
            if check.manifest is None and not allow_unverified:
                return RestoreResult(
                    False,
                    problem="旧备份没有 manifest，无法校验内容；"
                    "确认来源可靠后再允许未校验恢复",
                )

            # 先解压再备份：解压失败不会留下「备份了但没恢复」的空动作，
            # 也避免轮转把正在恢复的源文件删掉。
            try:
                staging, count = self._extract(source)
            except Exception as exc:
                return RestoreResult(False, problem=f"读取备份失败：{exc}")

            # 自动备份失败就中止：没有回滚点不允许动数据。
            try:
                rollback = self._create_backup(protect=source)
            except Exception as exc:
                shutil.rmtree(staging, ignore_errors=True)
                return RestoreResult(
                    False, problem=f"恢复前自动备份失败，已中止：{exc}"
                )

            try:
                self._apply_staging(staging)
            except Exception as exc:
                problem = self._rollback(rollback)
                return RestoreResult(
                    False,
                    rollback=rollback,
                    problem=f"恢复失败：{exc}"
                    + (f"；{problem}" if problem else "，已回滚"),
                )
            finally:
                shutil.rmtree(staging, ignore_errors=True)

            return RestoreResult(True, restored=count, rollback=rollback)

    def _allowed_roots(self) -> list[Path]:
        roots = {self._absolute(item).resolve() for item in self.directories}
        roots.add(self.db_dir.resolve())
        return list(roots)

    def _member_target(self, name: str) -> Path | None:
        """把压缩包内路径映射到项目内路径；越界、绝对路径、``..`` 一律拒绝。"""
        pure = PurePosixPath(name.replace("\\", "/"))
        if not pure.parts or pure.is_absolute() or ".." in pure.parts:
            return None
        target = (self.base_dir / Path(*pure.parts)).resolve()
        if not target.is_relative_to(self.base_dir):
            return None
        if not any(target.is_relative_to(root) for root in self._allowed_roots()):
            return None
        blocked = [self.target_dir, self.temp_dir, *self.sensitive_dirs]
        if any(
            target == item.resolve() or target.is_relative_to(item.resolve())
            for item in blocked
        ):
            return None
        return target

    def _extract(self, path: Path) -> tuple[Path, int]:
        """把备份解到临时目录，返回 ``(staging, 文件数)``。"""
        staging = Path(tempfile.mkdtemp(prefix="atri-restore-"))
        count = 0
        try:
            with zipfile.ZipFile(path) as archive:
                for member in archive.infolist():
                    if member.is_dir() or member.filename == MANIFEST_NAME:
                        continue
                    target = self._member_target(member.filename)
                    if target is None:
                        raise ValueError(f"备份内路径不安全：{member.filename}")
                    destination = staging / target.relative_to(self.base_dir)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(archive.read(member))
                    count += 1
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return staging, count

    def _apply_staging(self, staging: Path) -> None:
        """把 staging 里的文件写回项目目录。

        普通文件用 ``os.replace`` 原子替换；数据库不能这么干——Windows 下
        sqlite 连接一直开着，``os.replace`` 覆盖同路径会直接
        ``PermissionError``（WinError 5），恢复必然失败。改用 SQLite 自带的
        backup API 写回同一个文件：连接保持有效，正在跑的服务也能看到新数据。
        """
        for item in sorted(staging.rglob("*")):
            if not item.is_file():
                continue
            destination = self.base_dir / item.relative_to(staging)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if (
                destination.suffix.lower() in DB_SUFFIXES
                and destination.resolve().is_relative_to(self.db_dir)
            ):
                self._restore_database(item, destination)
                continue
            os.replace(item, destination)

    @staticmethod
    def _restore_database(source: Path, destination: Path) -> None:
        """把备份里的数据库内容灌回原文件，不换文件句柄。"""
        with (
            sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True) as src,
            sqlite3.connect(destination, timeout=30) as dst,
        ):
            src.backup(dst)

    def _rollback(self, backup: Path) -> str:
        """用恢复前自动生成的备份回滚；返回空串表示成功。"""
        try:
            staging, _ = self._extract(backup)
        except Exception as exc:
            log.error(f"回滚失败，无法读取备份 {backup.name}：{exc}")
            return f"回滚失败：{exc}"
        try:
            self._apply_staging(staging)
        except Exception as exc:
            log.error(f"回滚写入失败：{exc}")
            return f"回滚失败：{exc}"
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        log.warning(f"恢复失败，已回滚到 {backup.name}")
        return ""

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

    def _rotate(self, protect: Path | None = None) -> None:
        if self.keep <= 0:
            return
        backups = self.list_backups()
        protected = protect.resolve() if protect is not None else None
        for old in backups[: max(0, len(backups) - self.keep)]:
            if protected is not None and old.resolve() == protected:
                # 正在恢复的那份不能被轮转顺手删掉，否则「恢复完备份没了」。
                continue
            try:
                old.unlink()
                log.info(f"已删除旧备份：{old.name}")
            except OSError as e:
                log.warning(f"删除旧备份 {old.name} 失败：{e}")
