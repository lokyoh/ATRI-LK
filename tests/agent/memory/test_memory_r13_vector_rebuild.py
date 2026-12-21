import asyncio
import json
import sqlite3

import pytest

from ATRI.system.agent.agent.memory.database import (
    EMBEDDING_MODEL_KEY,
    LEXICAL_FALLBACK_SIMILARITY,
    MemoryDB,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("r13.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_embedding_model_lives_in_vector_column(db):
    db.add_memory(
        "布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "m"},
    )
    row = db.get_memory(1)

    assert EMBEDDING_MODEL_KEY not in row["metadata"]
    assert db.vector_model(1) == "m"
    assert [
        item["id"]
        for item in db.query_by_vector(
            [1.0, 0.0], top_k=5, chat_id="A", embedding_model="m"
        )
    ] == [1]

    db._table.update(
        {
            "metadata": json.dumps(
                {"chat_id": "A", EMBEDDING_MODEL_KEY: "old"}, ensure_ascii=False
            )
        },
        {"id": 1},
    )
    assert [
        item["id"]
        for item in db.query_by_vector(
            [1.0, 0.0], top_k=5, chat_id="A", embedding_model="m"
        )
    ] == [1]


def test_legacy_metadata_model_migrates_to_column(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    first = MemoryDB("legacy_model.db")
    first.add_memory(
        "布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "m"},
    )
    first.close()

    raw = sqlite3.connect(tmp_path / "legacy_model.db")
    raw.execute("UPDATE memory_vectors SET model = '' WHERE id = 1")
    raw.execute(
        "UPDATE memories SET metadata = ? WHERE id = 1",
        (json.dumps({"chat_id": "A", EMBEDDING_MODEL_KEY: "legacy"}),),
    )
    raw.commit()
    raw.close()

    reopened = MemoryDB("legacy_model.db")
    try:
        assert reopened.vector_model(1) == "legacy"
        assert EMBEDDING_MODEL_KEY not in reopened.get_memory(1)["metadata"]
    finally:
        reopened.close()


def test_lexical_fallback_recalls_untrusted_rows_with_like(db):
    db._fts_enabled = False
    db.add_memory(
        "她很喜欢布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "old"},
    )
    db.add_memory(
        "今天天气不错",
        embedding=[0.0, 1.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "m"},
    )

    fallback = db.query_lexical_fallback("布丁", "m", top_k=5, chat_id="A")
    assert [row["id"] for row in fallback] == [1]
    assert fallback[0]["similarity"] == pytest.approx(LEXICAL_FALLBACK_SIMILARITY)
    assert fallback[0]["lexical_fallback"] is True

    rows = db.query_hybrid(
        "布丁",
        [1.0, 0.0],
        top_k=5,
        chat_id="A",
        embedding_model="m",
    )
    by_id = {row["id"]: row for row in rows}
    assert 1 in by_id
    assert by_id[1]["lexical_fallback"] is True
    assert by_id[1]["vector_similarity"] == 0
    assert by_id[1]["lexical_similarity"] > 0


def test_lazy_rebuild_on_recall_hit(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    db.add_memory(
        "她很喜欢布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "old"},
    )

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return ("agent-embedding", "m")

        async def call_agent(self, *_a, **_k):
            class _Resp:
                def __init__(self):
                    self.content = [[0.5, 0.5]]

            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    rows = asyncio.run(mod.memory_manager.get_memories("布丁", 3, chat_id="A"))

    assert rows
    assert db.vector_model(1) == "m"
    assert db.is_vector_trusted(1, "m") is True


def test_lazy_rebuild_on_access_memory(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    db.add_memory(
        "她很喜欢布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "old"},
    )

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return ("agent-embedding", "m")

        async def call_agent(self, *_a, **_k):
            class _Resp:
                def __init__(self):
                    self.content = [[0.25, 0.75]]

            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    result = asyncio.run(mod.memory_manager.access_memory({"id": 1}, chat_id="A"))

    assert result is not None
    assert db.vector_model(1) == "m"


def test_backfill_resumes_from_persisted_cursor(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: True)
    for index in range(3):
        db.add_memory(f"记忆{index}", embedding=[], metadata={"chat_id": "A"})
    calls: list[str] = []

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return ("agent-embedding", "m")

        async def call_agent(self, _slot, text, *_a, **_k):
            calls.append(text)

            class _Resp:
                def __init__(self):
                    self.content = [[1.0, 0.0]]

            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    assert asyncio.run(mod.backfill_vectors(limit=1)) == 1
    cursor = db.get_rebuild_cursor("m")
    assert cursor > 0
    assert len(calls) == 1
    assert db.count_vectors_needing_rebuild("m") == 2

    db.close()
    reopened = MemoryDB("r13.db")
    try:
        assert reopened.get_rebuild_cursor("m") == cursor
        db = reopened
        monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
        monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
        assert asyncio.run(mod.backfill_vectors(limit=1)) == 1
        assert asyncio.run(mod.backfill_vectors(limit=1)) == 1
        assert len(calls) == 3
        assert len(set(calls)) == 3
        assert db.vectors_needing_rebuild("m") == []
    finally:
        reopened.close()
