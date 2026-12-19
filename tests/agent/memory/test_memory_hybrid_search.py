"""S10 + R7：记忆混合检索与写路径事务化。

FTS5 负责专名 / 编号 / 日期的字面召回，向量负责语义；两轨 min-max
归一后按 0.7 / 0.3 融合。主表、向量副表、FTS 必须同一事务，向量写失败
时主表不能留下半条记忆。
"""

import sqlite3
import time

import pytest

from ATRI.system.agent.agent.memory.database import (
    MemoryDB,
    _fts_content,
    _fts_match,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("hybrid.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_fts_tokens_cover_cjk_bigrams_and_numbers():
    content = _fts_content("编号#4412 布丁")

    assert "布" in content
    assert "布丁" in content
    assert "编号" in content
    assert "4412" in content
    # 编号里的 # 会被 unicode61 当分隔符，真正可检索的是数字本身。
    assert _fts_match("#4412") == '"4412"'
    assert '"布丁"' in _fts_match("布丁")
    assert _fts_match("？？") == ""


def test_query_by_fts_finds_literal_number(db):
    row = db.add_memory(
        "订单编号 #4412 已经发货", embedding=[0.0, 1.0], metadata={"chat_id": "A"}
    )

    rows = db.query_by_fts("#4412", top_k=5, chat_id="A")

    assert [item["id"] for item in rows] == [row["id"]]
    assert rows[0]["similarity"] > 0


def test_query_by_fts_respects_chat_and_subject(db):
    db.add_memory(
        "编号 #4412",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", "subject": "u1"},
    )
    db.add_memory(
        "编号 #4412",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "B", "subject": "u2"},
    )

    rows = db.query_by_fts("#4412", top_k=5, chat_id="A", subject="u1")

    assert len(rows) == 1
    assert rows[0]["metadata"]["chat_id"] == "A"


def test_hybrid_recalls_literal_match_without_vector_similarity(db):
    literal = db.add_memory(
        "订单编号 #4412 已经发货",
        embedding=[0.0, 1.0],
        metadata={"chat_id": "A"},
    )
    db.add_memory(
        "今天聊了别的事情",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A"},
    )

    rows = db.query_hybrid("#4412", [1.0, 0.0], top_k=5, chat_id="A")

    ids = [item["id"] for item in rows]
    assert literal["id"] in ids
    literal_row = next(item for item in rows if item["id"] == literal["id"])
    assert literal_row["lexical_similarity"] > 0
    assert literal_row["vector_similarity"] == 0


def test_hybrid_without_vector_normalizes_lexical_scores(db):
    db.add_memory("编号 #4412", embedding=[], metadata={"chat_id": "A"})

    rows = db.query_hybrid("#4412", None, top_k=1, chat_id="A")

    assert len(rows) == 1
    assert rows[0]["similarity"] == pytest.approx(1.0)


def test_replace_updates_fts_index(db):
    row = db.add_memory("编号 #4412", embedding=[1.0, 0.0], metadata={"chat_id": "A"})

    replaced = db.add_memory(
        "编号 #9999",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A"},
        merge_strategy="replace",
    )

    assert replaced["id"] == row["id"]
    assert db.query_by_fts("#4412", chat_id="A") == []
    assert [item["id"] for item in db.query_by_fts("#9999", chat_id="A")] == [row["id"]]


def test_purge_expired_removes_fts_row(db):
    db.add_memory(
        "过期的编号 #4412",
        embedding=[],
        metadata={"chat_id": "A"},
        valid_until=time.time() - 10,
    )

    assert db.purge_expired(grace_days=0) == 1
    assert db.query_by_fts("#4412", chat_id="A") == []


def test_vector_write_failure_rolls_back_main_table(db, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("向量写入失败")

    monkeypatch.setattr(db, "_write_vector_tx", boom)

    with pytest.raises(RuntimeError, match="向量写入失败"):
        db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})

    assert db._table.select_all() == []
    assert db.query_by_fts("布丁", chat_id="A") == []


def test_old_memories_table_is_backfilled_to_fts(tmp_path, monkeypatch):
    """版本 1 的老库启动后，已有记忆必须进入 FTS。"""
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    legacy = MemoryDB("legacy.db")
    legacy.close()

    raw = sqlite3.connect(tmp_path / "legacy.db")
    raw.execute("DELETE FROM memories")
    raw.execute("DROP TABLE memories_fts")
    raw.execute(
        "INSERT INTO memories (content, embedding, importance, decay_rate, metadata,"
        " created_at, last_accessed) VALUES (?, '', 1.0, 1e-7, ?, ?, ?)",
        ("旧记忆里的编号 #4412", '{"chat_id":"A"}', 1.0, 1.0),
    )
    raw.execute("UPDATE TABLEVERSION SET VERSION = 1 WHERE TABLENAME = 'memories'")
    raw.commit()
    raw.close()

    memory_db = MemoryDB("legacy.db")
    try:
        rows = memory_db.query_by_fts("#4412", chat_id="A")
        assert len(rows) == 1
        assert rows[0]["content"] == "旧记忆里的编号 #4412"
    finally:
        memory_db.close()
