"""0 点日任务里的向量补算。"""

import asyncio

import pytest

from ATRI.system.agent.agent.memory.database import EMBEDDING_MODEL_KEY, MemoryDB


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("backfill.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_picks_rows_without_vector(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    db.add_memory(
        "年糕",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "m"},
    )

    pending = db.vectors_needing_rebuild("m", limit=10)
    assert [item["content"] for item in pending] == ["布丁"]


def test_picks_rows_from_other_model(db):
    db.add_memory(
        "布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "old"},
    )
    pending = db.vectors_needing_rebuild("new", limit=10)
    assert [item["model"] for item in pending] == ["old"]


def test_skips_rows_already_on_model(db):
    db.add_memory(
        "布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "m"},
    )
    assert db.vectors_needing_rebuild("m") == []


def test_orders_by_importance_then_recent(db):
    db.add_memory("低", embedding=[], metadata={"chat_id": "A"}, importance=0.2)
    db.add_memory("高", embedding=[], metadata={"chat_id": "A"}, importance=0.9)
    pending = db.vectors_needing_rebuild("m", limit=10)
    assert [item["content"] for item in pending] == ["高", "低"]


def test_limit_is_respected(db):
    for index in range(5):
        db.add_memory(f"记忆{index}", embedding=[], metadata={"chat_id": "A"})
    assert len(db.vectors_needing_rebuild("m", limit=2)) == 2


def test_count_matches_pending(db):
    """计数口径必须与待补列表一致，否则按钮上的「待补 N」会骗人。"""
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    db.add_memory(
        "年糕",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "m"},
    )
    db.add_memory(
        "绿茶",
        embedding=[0.0, 1.0],
        metadata={"chat_id": "A", EMBEDDING_MODEL_KEY: "old"},
    )

    assert db.count_vectors_needing_rebuild("m") == 2
    assert db.count_vectors_needing_rebuild("m") == len(
        db.vectors_needing_rebuild("m", limit=10)
    )


def test_update_embedding_writes_vector_and_model(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    assert db.update_embedding(1, [0.5, 0.5], "m", expected_model="") is True

    row = db.get_memory(1)
    assert row["embedding"] == pytest.approx([0.5, 0.5])
    assert db.vector_model(1) == "m"
    assert EMBEDDING_MODEL_KEY not in row["metadata"]


def test_update_embedding_is_optimistic(db):
    """旧标识已经变了（别人先补过）就放弃，避免重复计费。"""
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    db.update_embedding(1, [0.1, 0.9], "m")

    assert db.update_embedding(1, [0.9, 0.1], "m", expected_model="") is False
    # float32 BLOB 存回来会有精度误差，按近似比较。
    stored = db.get_memory(1)["embedding"]
    assert stored == pytest.approx([0.1, 0.9])


def test_update_embedding_does_not_count_as_recall(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    before = db.get_memory(1)["last_accessed"]
    db.update_embedding(1, [0.5, 0.5], "m")
    assert db.get_memory(1)["last_accessed"] == pytest.approx(before)


def test_backfill_writes_every_pending(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: True)

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return ("agent-embedding", "m")

        async def call_agent(self, _slot, text, *_a, **_k):
            size = float(len(text))

            class _Resp:
                content = [[size, 1.0]]  # noqa: RUF012

            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    db.add_memory("年糕", embedding=[], metadata={"chat_id": "A"})

    assert asyncio.run(mod.backfill_vectors()) == 2
    assert db.vector_model(1) == "m"
    assert EMBEDDING_MODEL_KEY not in db.get_memory(1)["metadata"]
    assert db.vectors_needing_rebuild("m") == []


def test_backfill_stops_on_model_error(db, monkeypatch):
    """调用失败就中止本轮，不要继续烧配额。"""
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return ("agent-embedding", "m")

        async def call_agent(self, *_a, **_k):
            raise RuntimeError("配额用尽")

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    for index in range(3):
        db.add_memory(f"记忆{index}", embedding=[], metadata={"chat_id": "A"})

    assert asyncio.run(mod.backfill_vectors()) == 0
    assert len(db.vectors_needing_rebuild("m")) == 3


def test_backfill_is_noop_without_model(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: False)

    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    assert asyncio.run(mod.backfill_vectors()) == 0


def test_daily_task_runs_backfill(monkeypatch):
    from ATRI.system.agent.agent import daily_task

    calls: list[str] = []

    async def fake_summarize():
        calls.append("summarize")

    async def fake_backfill():
        calls.append("backfill")

    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "summarize_memories", fake_summarize)
    monkeypatch.setattr(mod, "backfill_vectors", fake_backfill)

    asyncio.run(daily_task.agent_daily_task())
    # 整日日程生成已废弃（generate_schedule 是 no-op），每日任务不再调用它。
    assert calls == ["summarize", "backfill"]
