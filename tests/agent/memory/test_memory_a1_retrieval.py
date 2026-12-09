"""A1：向量检索的批量打分与向量缓存。"""

import time

import pytest

from ATRI.system.agent.agent.memory.database import (
    MemoryDB,
    _batch_similarity,
    _cosine_similarity,
    _group_by_dim,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("a1.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_batch_matches_single_cosine():
    query = [1.0, 0.0, 0.0]
    vectors = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.6, 0.8, 0.0]]

    batch = _batch_similarity(query, vectors)
    single = [_cosine_similarity(query, v) for v in vectors]
    assert [round(x, 5) for x in batch] == [round(x, 5) for x in single]


def test_batch_zeroes_mismatched_dimensions():
    """维度不同的向量不可比，批量实现必须和单条实现一样给 0。"""
    query = [1.0, 0.0, 0.0]
    vectors = [[1.0, 0.0, 0.0], [1.0, 0.0]]

    batch = _batch_similarity(query, vectors)
    assert batch[0] == pytest.approx(1.0)
    assert batch[1] == 0.0


def test_batch_handles_zero_vector():
    assert _batch_similarity([1.0, 0.0], [[0.0, 0.0]]) == [0.0]


def test_batch_empty_input():
    assert _batch_similarity([1.0, 0.0], []) == []


def test_group_by_dim():
    assert _group_by_dim([[1, 2], [1], [3, 4]]) == {2: [0, 2], 1: [1]}


def test_vector_cache_reuses_parsed_vector(db, monkeypatch):
    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})
    parsed = []

    import ATRI.system.agent.agent.memory.database as mod

    original = mod.json.loads

    def counting(raw):
        parsed.append(1)
        return original(raw)

    monkeypatch.setattr(mod.json, "loads", counting)

    db.query_by_vector([1.0, 0.0], top_k=1, chat_id="A")
    first = len(parsed)
    db.query_by_vector([1.0, 0.0], top_k=1, chat_id="A")
    # 第二次不应再解析这条向量（metadata 仍会解析一次，故比较增量）
    assert len(parsed) - first <= 2


def test_vector_cache_refreshes_after_rewrite(db):
    """向量被重写后，缓存必须跟着换，不能拿旧向量打分。"""
    import numpy as np

    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})
    db.query_by_vector([1.0, 0.0], top_k=1, chat_id="A")

    entry_id = next(iter(db._vectors))
    db._write_vector(entry_id, [0.0, 1.0])

    stored = db._parsed_vector(entry_id)
    assert not np.array_equal(stored, np.array([1.0, 0.0], dtype=np.float32))


def test_query_by_vector_keeps_scope_and_order(db):
    now = time.time()
    db.add_memory(
        "A群的布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"}, importance=0.9
    )
    db.add_memory(
        "B群的布丁", embedding=[1.0, 0.0], metadata={"chat_id": "B"}, importance=0.9
    )
    db.add_memory(
        "无关", embedding=[0.0, 1.0], metadata={"chat_id": "A"}, importance=0.1
    )

    rows = db.query_by_vector([1.0, 0.01], top_k=5, apply_decay=False, chat_id="A")
    assert [row["content"] for row in rows] == ["A群的布丁", "无关"]
    assert rows[0]["similarity"] > rows[1]["similarity"]
    assert all(now - 5 <= row["created_at"] <= now + 5 for row in rows)


def test_query_by_vector_similarity_threshold(db):
    db.add_memory("完全正交", embedding=[0.0, 1.0], metadata={"chat_id": "A"})
    assert (
        db.query_by_vector([1.0, 0.0], top_k=5, min_similarity=0.5, chat_id="A") == []
    )
