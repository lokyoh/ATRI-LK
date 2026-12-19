from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from tortoise import Tortoise, connections
from tortoise.exceptions import ConfigurationError

from ATRI.exceptions import DatabaseMigrationError, str_traceback
from ATRI.log import log

#: 基线版本：只表示版本表已经就绪，不对应任何 DDL。
BASELINE_VERSION = 0

VERSION_TABLE = "atrilk_schema_version"

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Migration:
    """一条手写迁移。

    :param app: Tortoise 连接名（与 ``Tortoise.init`` 里的 connection 别名一致）
    :param version: 该 app 内的版本号，从 1 开始
    :param name: 简短说明，写进版本表便于排查
    :param upgrade: 在事务内执行的迁移函数
    :param required: 失败时是否阻断启动；可选迁移失败只记 error
    """

    app: str
    version: int
    name: str
    upgrade: Callable[[Any], Awaitable[None]]
    required: bool = True


#: 全局迁移登记表。模块 import 时按需追加，启动时统一执行。
MIGRATIONS: list[Migration] = []


def register_migration(migration: Migration) -> Migration:
    """登记一条迁移；重复的 ``(app, version)`` 直接报错。"""
    _validate([migration])
    MIGRATIONS.append(migration)
    return migration


def _validate(migrations: Sequence[Migration]) -> None:
    seen: set[tuple[str, int]] = set()
    for migration in migrations:
        if not _IDENT_RE.fullmatch(str(migration.app)):
            raise ValueError(f"迁移 app 名不合法：{migration.app!r}")
        if migration.version < 1:
            raise ValueError(
                f"迁移版本号必须从 1 开始：{migration.app}#{migration.version}"
            )
        key = (migration.app, migration.version)
        if key in seen:
            raise ValueError(f"迁移版本重复：{migration.app}#{migration.version}")
        seen.add(key)


def _ident(name: str) -> str:
    """表名 / 列名只允许简单标识符，避免拼 SQL 时被注入。"""
    if not _IDENT_RE.fullmatch(str(name)):
        raise ValueError(f"非法的表名或列名：{name!r}")
    return str(name)


async def apply_migrations(
    connection_names: Iterable[str] | None = None,
    *,
    migrations: Sequence[Migration] | None = None,
    strict: bool = True,
) -> list[Migration]:
    """按版本号执行未应用的迁移，返回本次真正执行的条目。

    :param connection_names: 要处理的连接；默认取当前 Tortoise 配置里的全部
    :param migrations: 迁移清单；默认使用全局 ``MIGRATIONS``
    :param strict: ``True`` 时必需迁移失败会抛 ``DatabaseMigrationError``
    """
    items = tuple(MIGRATIONS if migrations is None else migrations)
    _validate(items)
    names = (
        tuple(connection_names)
        if connection_names is not None
        else tuple(connections.db_config.keys())
    )

    applied: list[Migration] = []
    for name in names:
        try:
            conn = Tortoise.get_connection(name)
        except ConfigurationError:
            log.debug(f"跳过未知数据库连接：{name}")
            continue

        await conn.execute_script(
            f"CREATE TABLE IF NOT EXISTS {VERSION_TABLE} ("
            " app TEXT NOT NULL,"
            " version INTEGER NOT NULL,"
            " name TEXT NOT NULL DEFAULT '',"
            " applied_at REAL NOT NULL,"
            " PRIMARY KEY (app, version)"
            ")"
        )
        done = await _applied_versions(conn, name)
        if not done:
            await conn.execute_query(
                f"INSERT INTO {VERSION_TABLE} (app, version, name, applied_at)"
                " VALUES (?, ?, ?, ?)",
                [name, BASELINE_VERSION, "baseline", time.time()],
            )
            done = {BASELINE_VERSION}

        pending = sorted(
            (m for m in items if m.app == name and m.version not in done),
            key=lambda m: m.version,
        )
        for migration in pending:
            try:
                async with conn._in_transaction() as tx:
                    await migration.upgrade(tx)
                    await tx.execute_query(
                        f"INSERT INTO {VERSION_TABLE}"
                        " (app, version, name, applied_at) VALUES (?, ?, ?, ?)",
                        [
                            migration.app,
                            migration.version,
                            migration.name,
                            time.time(),
                        ],
                    )
            except Exception as exc:
                if migration.required and strict:
                    raise DatabaseMigrationError(
                        f"数据库迁移失败：{migration.app}#{migration.version} "
                        f"({migration.name})：{str_traceback(exc)}"
                    ) from exc
                log.error(
                    f"数据库迁移失败，已跳过：{migration.app}#{migration.version} "
                    f"({migration.name})：{str_traceback(exc)}"
                )
                continue
            applied.append(migration)
            log.success(
                f"数据库迁移完成：{migration.app}#{migration.version} ({migration.name})"
            )
    return applied


async def _applied_versions(conn: Any, app: str) -> set[int]:
    _, rows = await conn.execute_query(
        f"SELECT version FROM {VERSION_TABLE} WHERE app = ?", [app]
    )
    return {int(row[0]) for row in rows}


# ------------------------------------------------------------ 迁移常用工具


async def table_exists(conn: Any, table: str) -> bool:
    _, rows = await conn.execute_query(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        [_ident(table)],
    )
    return bool(rows)


async def column_names(conn: Any, table: str) -> set[str]:
    """读一张表的列名；表不存在时返回空集合。"""
    table = _ident(table)
    if not await table_exists(conn, table):
        return set()
    _, rows = await conn.execute_query(f'PRAGMA table_info("{table}")')
    result: set[str] = set()
    for row in rows:
        try:
            result.add(str(row["name"]))
        except (IndexError, KeyError, TypeError):
            result.add(str(row[1]))
    return result


async def has_column(conn: Any, table: str, column: str) -> bool:
    return _ident(column) in await column_names(conn, table)


async def add_column(conn: Any, table: str, column: str, ddl: str) -> bool:
    """幂等补列：已存在时返回 ``False``，真的加了返回 ``True``。"""
    if await has_column(conn, table, column):
        return False
    await conn.execute_query(
        f'ALTER TABLE "{_ident(table)}" ADD COLUMN "{_ident(column)}" {ddl}'
    )
    return True


# ------------------------------------------------------------ 漂移自检


async def check_model_schema(connection_name: str, models: Iterable[Any]) -> list[str]:
    """对比 Tortoise 模型与实际表结构，返回 ``表.列`` 形式的缺失项。

    只记日志、不自动补：自动 ALTER 需要知道类型与默认值，猜错比缺列更糟。
    真正的补列走登记迁移；这里负责让「忘了登记」在启动时立刻可见。
    """
    try:
        conn = Tortoise.get_connection(connection_name)
    except ConfigurationError:
        return []

    problems: list[str] = []
    for model in models:
        meta = getattr(model, "_meta", None)
        table = getattr(meta, "db_table", "")
        if not table:
            continue
        columns = await column_names(conn, table)
        if not columns:
            # 表还没建出来（或不是本连接负责的模型），不当作缺列。
            continue
        for field in getattr(meta, "fields", ()):
            column = getattr(field, "source_field", "") or getattr(
                field, "model_field_name", ""
            )
            if column and column not in columns:
                problems.append(f"{table}.{column}")

    if problems:
        log.error(
            "数据库表结构落后于模型，请补一条登记迁移："
            + "、".join(sorted(set(problems)))
        )
    return problems
