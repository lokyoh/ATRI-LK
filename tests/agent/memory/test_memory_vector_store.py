"""向量副表 + float32 BLOB + 有界缓存。"""

import json

import pytest

from ATRI.system.agent.agent.memory.database import (
    MemoryDB,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("store.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_vector_goes_to_side_table(db):
    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})

    assert db._table.select("embedding", {"id": 1})[0][0] == ""
    side = db._vectors_table.select("dim, vec", {"id": 1})
    assert side and side[0][0] == 2 and side[0][1]


def test_vector_round_trips_as_float32(db):
    db.add_memory("布丁", embedding=[0.5, 0.25], metadata={"chat_id": "A"})
    assert db.get_memory(1)["embedding"] == pytest.approx([0.5, 0.25])


def test_empty_vector_writes_no_blob(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    assert db.get_memory(1)["embedding"] == []
    assert db._vector_len(1) == 0


def test_migration_moves_legacy_json(tmp_path, monkeypatch):
    """老库的 JSON 向量列会被搬进副表并清空。"""
    import sqlite3

    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    legacy = MemoryDB("store.db")
    legacy._db.disconnect()

    raw = sqlite3.connect(tmp_path / "store.db")
    raw.execute("DELETE FROM memories")
    raw.execute(
        "INSERT INTO memories (content, embedding, importance, decay_rate, metadata,"
        " created_at, last_accessed) VALUES (?,?,?,?,?,?,?)",
        ("旧记忆", json.dumps([0.3, 0.7]), 0.5, 1e-7, '{"chat_id":"A"}', 1.0, 1.0),
    )
    raw.commit()
    raw.close()

    memory_db = MemoryDB("store.db")
    try:
        assert memory_db._table.select("embedding", {"id": 1})[0][0] == ""
        assert memory_db.get_memory(1)["embedding"] == pytest.approx([0.3, 0.7])
    finally:
        memory_db.close()


def test_rewrite_updates_side_table(db):
    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})
    db.update_embedding(1, [0.0, 1.0], "m", expected_model="")

    assert db.get_memory(1)["embedding"] == pytest.approx([0.0, 1.0])


def test_cache_is_bounded(db, monkeypatch):
    import ATRI.system.agent.agent.memory.database as mod

    monkeypatch.setattr(mod, "VECTOR_CACHE_SIZE", 3)
    for index in range(8):
        db.add_memory(
            f"记忆{index}", embedding=[float(index), 1.0], metadata={"chat_id": "A"}
        )
    for index in range(1, 9):
        db._parsed_vector(index)

    assert len(db._vectors) == 3
    assert sorted(db._vectors) == [6, 7, 8]


def test_cache_reuses_same_object(db):
    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})
    first = db._parsed_vector(1)
    second = db._parsed_vector(1)
    assert first is second


def test_write_invalidates_cache(db):
    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})
    db._parsed_vector(1)
    db.update_embedding(1, [0.0, 1.0], "m", expected_model="")

    assert 1 not in db._vectors
    assert db._parsed_vector(1) == pytest.approx([0.0, 1.0])


def test_vector_model_tag_stored(db):
    db.add_memory(
        "布丁", embedding=[1.0], metadata={"chat_id": "A", "embedding_model": "m"}
    )
    assert db._vectors_table.select("model", {"id": 1})[0][0] == "m"
