"""S5：Tortoise 侧的 schema 迁移登记。

覆盖四件事：
* 旧表能补列且数据不丢；
* 二次启动幂等；
* 迁移失败整条回滚，版本表不留半成品；
* 可选迁移失败不挡启动，缺列自检能把漂移报出来。
"""

from types import SimpleNamespace

import pytest
from tortoise import Tortoise, connections

from ATRI.database import migrate
from ATRI.exceptions import DatabaseMigrationError

CONNECTION = "default"


async def _detach_tortoise() -> None:
    """把 Tortoise 拉回未初始化状态，避免用例之间共用连接。"""
    if connections._db_config:
        await connections.close_all(discard=True)
    await Tortoise._reset_apps()
    Tortoise._inited = False


@pytest.fixture
async def conn(tmp_path):
    saved_config = connections._db_config
    await _detach_tortoise()
    await Tortoise.init(
        config={
            "connections": {
                CONNECTION: {
                    "engine": "tortoise.backends.sqlite",
                    "credentials": {
                        "file_path": str(tmp_path / "migrate.sqlite3"),
                    },
                }
            },
            "apps": {
                "models": {
                    "models": [],
                    "default_connection": CONNECTION,
                }
            },
        }
    )
    try:
        yield Tortoise.get_connection(CONNECTION)
    finally:
        await connections.close_all(discard=True)
        await Tortoise._reset_apps()
        Tortoise._inited = False
        connections._db_config = saved_config


async def _versions(conn) -> list[tuple[int, str]]:
    _, rows = await conn.execute_query(
        f"SELECT version, name FROM {migrate.VERSION_TABLE} ORDER BY version"
    )
    return [(int(row[0]), str(row[1])) for row in rows]


async def test_fresh_database_records_baseline_once(conn):
    assert await migrate.apply_migrations([CONNECTION]) == []
    assert await _versions(conn) == [(0, "baseline")]

    assert await migrate.apply_migrations([CONNECTION]) == []
    assert await _versions(conn) == [(0, "baseline")]


async def test_old_table_gets_column_and_keeps_rows(conn):
    await conn.execute_script(
        "CREATE TABLE probe_old (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
    )
    await conn.execute_script("INSERT INTO probe_old (value) VALUES ('hello')")

    async def upgrade(tx):
        assert await migrate.add_column(
            tx, "probe_old", "note", "TEXT NOT NULL DEFAULT ''"
        )

    migration = migrate.Migration(CONNECTION, 1, "add note", upgrade)
    assert await migrate.apply_migrations([CONNECTION], migrations=[migration]) == [
        migration
    ]

    columns = await migrate.column_names(conn, "probe_old")
    assert {"id", "value", "note"} <= columns
    _, rows = await conn.execute_query("SELECT value, note FROM probe_old")
    assert (str(rows[0][0]), str(rows[0][1])) == ("hello", "")

    # 第二版启动不再执行同一条迁移。
    assert await migrate.apply_migrations([CONNECTION], migrations=[migration]) == []


async def test_failed_migration_rolls_back(conn):
    async def upgrade(tx):
        await tx.execute_query("CREATE TABLE probe_boom (id INTEGER PRIMARY KEY)")
        await tx.execute_query("SELECT missing FROM nowhere")

    migration = migrate.Migration(CONNECTION, 1, "boom", upgrade)
    with pytest.raises(DatabaseMigrationError):
        await migrate.apply_migrations([CONNECTION], migrations=[migration])

    assert not await migrate.table_exists(conn, "probe_boom")
    assert await _versions(conn) == [(0, "baseline")]


async def test_optional_migration_failure_does_not_block_startup(conn):
    async def upgrade(tx):
        await tx.execute_query("CREATE TABLE probe_optional (id INTEGER PRIMARY KEY)")
        await tx.execute_query("SELECT missing FROM nowhere")

    migration = migrate.Migration(CONNECTION, 1, "optional", upgrade, required=False)
    assert await migrate.apply_migrations([CONNECTION], migrations=[migration]) == []
    assert not await migrate.table_exists(conn, "probe_optional")
    assert await _versions(conn) == [(0, "baseline")]


async def test_migrations_are_scoped_per_app(conn):
    async def upgrade(tx):
        await tx.execute_query("CREATE TABLE probe_other (id INTEGER PRIMARY KEY)")

    migration = migrate.Migration("other", 1, "other app", upgrade)
    assert await migrate.apply_migrations([CONNECTION], migrations=[migration]) == []
    assert await _versions(conn) == [(0, "baseline")]
    assert not await migrate.table_exists(conn, "probe_other")


async def test_migrations_run_in_version_order(conn):
    order: list[int] = []

    def make(version: int):
        async def upgrade(tx):
            order.append(version)
            await tx.execute_query(f"CREATE TABLE probe_v{version} (id INTEGER)")

        return migrate.Migration(CONNECTION, version, f"v{version}", upgrade)

    applied = await migrate.apply_migrations(
        [CONNECTION], migrations=[make(3), make(1), make(2)]
    )
    assert order == [1, 2, 3]
    assert [m.version for m in applied] == [1, 2, 3]


def test_duplicate_or_invalid_migration_registry_is_rejected():
    async def upgrade(tx):
        return None

    duplicate = [
        migrate.Migration(CONNECTION, 1, "a", upgrade),
        migrate.Migration(CONNECTION, 1, "b", upgrade),
    ]
    with pytest.raises(ValueError, match="重复"):
        migrate._validate(duplicate)

    with pytest.raises(ValueError, match="从 1 开始"):
        migrate._validate([migrate.Migration(CONNECTION, 0, "zero", upgrade)])


async def test_add_column_is_idempotent(conn):
    await conn.execute_script("CREATE TABLE probe_idem (id INTEGER PRIMARY KEY)")
    assert await migrate.add_column(conn, "probe_idem", "note", "TEXT DEFAULT ''")
    assert not await migrate.add_column(conn, "probe_idem", "note", "TEXT DEFAULT ''")


async def test_drift_detection_reports_missing_column(conn):
    await conn.execute_script("CREATE TABLE drift_probe (id INTEGER PRIMARY KEY)")
    field = SimpleNamespace(source_field="name", model_field_name="name")
    model = SimpleNamespace(
        _meta=SimpleNamespace(db_table="drift_probe", fields=[field])
    )

    assert await migrate.check_model_schema(CONNECTION, [model]) == ["drift_probe.name"]

    await migrate.add_column(conn, "drift_probe", "name", "TEXT DEFAULT ''")
    assert await migrate.check_model_schema(CONNECTION, [model]) == []
