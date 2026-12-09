"""记忆生命周期：过期记忆退出检索，并在宽限期后被清理。"""

import time

import pytest

from ATRI.system.agent.agent.memory.database import (
    EXPIRED_GRACE_DAYS,
    VALID_UNTIL_KEY,
    MemoryDB,
    is_expired,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """sqlite.py 里 `from ... import DB_DIR` 是模块级绑定，必须打在它身上。"""
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("expiry.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def _add(db, content, valid_until=0.0):
    meta = {"chat_id": "1"}
    if valid_until:
        meta[VALID_UNTIL_KEY] = valid_until
    return db.add_memory(content, embedding=[], metadata=meta)


# ------------------------------------------------------------ 过期判定


def test_is_expired_basics():
    now = time.time()
    assert not is_expired({})
    assert not is_expired({VALID_UNTIL_KEY: 0})
    assert not is_expired({VALID_UNTIL_KEY: now + 3600})
    assert is_expired({VALID_UNTIL_KEY: now - 1})
    assert not is_expired({VALID_UNTIL_KEY: "abc"})


# ------------------------------------------------------------ 检索层挡住


def test_expired_not_in_lexical_search(db):
    now = time.time()
    _add(db, "过期的事情要考试", now - 3600)
    _add(db, "永久的事情要上班")
    rows = db.query_by_lexical("事情", top_k=10, chat_id="1")
    assert [r["content"] for r in rows] == ["永久的事情要上班"]


# ------------------------------------------------------------ 宽限期内不删


def test_freshly_expired_survives_purge(db):
    now = time.time()
    _add(db, "刚过期", now - 3600)
    assert db.purge_expired(grace_days=EXPIRED_GRACE_DAYS) == 0
    assert [m["content"] for m in db.all_memories()] == ["刚过期"]


def test_expired_within_grace_survives(db):
    now = time.time()
    _add(db, "过期两天", now - 2 * 86400)
    assert db.purge_expired(grace_days=7) == 0
    assert len(db.all_memories()) == 1


# ------------------------------------------------------------ 超期删除


def test_purge_removes_only_long_expired(db):
    now = time.time()
    _add(db, "过期很久", now - 30 * 86400)
    _add(db, "刚过期", now - 3600)
    _add(db, "还没过期", now + 86400)
    _add(db, "永久")

    removed = db.purge_expired(grace_days=7)

    assert removed == 1
    remain = {m["content"] for m in db.all_memories()}
    assert remain == {"刚过期", "还没过期", "永久"}


def test_purge_clears_vector_rows_too(db):
    now = time.time()
    mem = _add(db, "过期很久", now - 30 * 86400)
    db._write_vector(int(mem["id"]), [1.0, 0.0], "m")
    assert db._vectors_table.select("id", {"id": int(mem["id"])})

    db.purge_expired(grace_days=7)

    assert not db._vectors_table.select("id", {"id": int(mem["id"])})


def test_purge_is_idempotent(db):
    now = time.time()
    _add(db, "过期很久", now - 30 * 86400)
    assert db.purge_expired(grace_days=7) == 1
    assert db.purge_expired(grace_days=7) == 0


def test_purge_zero_grace_removes_any_expired(db):
    now = time.time()
    _add(db, "刚过期", now - 1)
    assert db.purge_expired(grace_days=0) == 1


def test_purge_never_touches_permanent(db):
    _add(db, "永久一")
    _add(db, "永久二")
    assert db.purge_expired(grace_days=0) == 0
    assert len(db.all_memories()) == 2


# ------------------------------------------------------------ 接入每日任务


def test_daily_task_calls_purge(monkeypatch):
    """清理必须挂在每日总结里，否则只是躺着的工具函数。"""
    import ATRI.system.agent.agent.memory.manage as mod

    calls = []

    class _Db:
        def decay_all(self):
            calls.append("decay")

        def purge_expired(self, grace_days):
            calls.append(("purge", grace_days))
            return 0

    class _Mgr:
        database = _Db()

    monkeypatch.setattr(mod, "memory_manager", _Mgr())
    monkeypatch.setattr(mod.llm_manager, "has_slot", lambda *_: False)

    import asyncio

    asyncio.run(mod.summarize_memories())

    assert "decay" in calls
    assert ("purge", EXPIRED_GRACE_DAYS) in calls
