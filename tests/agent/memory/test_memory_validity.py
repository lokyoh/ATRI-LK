"""第 1 项：时效性——过期事实退出检索而不是继续污染判断。"""

import asyncio
import datetime
import time

import pytest

from ATRI.system.agent.agent.memory.database import (
    VALID_UNTIL_KEY,
    MemoryDB,
    is_expired,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("validity.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_no_stamp_never_expires():
    assert is_expired({}) is False
    assert is_expired({"valid_until": 0}) is False
    assert is_expired({"valid_until": ""}) is False


def test_past_stamp_expires():
    assert is_expired({VALID_UNTIL_KEY: time.time() - 10}) is True


def test_future_stamp_is_alive():
    assert is_expired({VALID_UNTIL_KEY: time.time() + 3600}) is False


def test_expired_leaves_vector_search(db):
    db.add_memory(
        "明天要上学",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "G", VALID_UNTIL_KEY: time.time() - 60},
    )
    # 用不同向量避开写入期的近似合并（否则两条会被并成一条）。
    db.add_memory("她怕冷", embedding=[0.0, 1.0], metadata={"chat_id": "G"})

    rows = db.query_by_vector([0.0, 1.0], top_k=5, chat_id="G")
    assert [row["content"] for row in rows] == ["她怕冷"]


def test_expired_leaves_lexical_search(db):
    db.add_memory(
        "明天要上学",
        embedding=[],
        metadata={"chat_id": "G", VALID_UNTIL_KEY: time.time() - 60},
    )
    db.add_memory("她怕冷", embedding=[], metadata={"chat_id": "G"})

    rows = db.query_by_lexical("明天", chat_id="G")
    assert rows == []


def test_valid_row_is_still_retrievable(db):
    db.add_memory(
        "寒假要在实训室学习",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "G", VALID_UNTIL_KEY: time.time() + 86400},
    )
    assert db.query_by_vector([1.0, 0.0], top_k=3, chat_id="G")


def test_expired_row_is_kept_not_deleted(db):
    db.add_memory(
        "明天要上学",
        embedding=[],
        metadata={"chat_id": "G", VALID_UNTIL_KEY: time.time() - 60},
    )
    assert db.get_memory(1) is not None


def test_expired_excluded_from_consolidation(db):
    """已经失效的事实不该再被拿去归并成新的概括。"""
    for index in range(8):
        db.add_memory(
            f"旧事{index}",
            embedding=[],
            metadata={"chat_id": "G", VALID_UNTIL_KEY: time.time() - 60},
        )
        db._table.update({"created_at": time.time() - 40 * 86400}, {"id": index + 1})

    groups = db.unconsolidated_groups(min_size=4, limit=5, min_age_days=7)
    assert [item["id"] for group in groups for item in group["memories"]] == []


def test_add_memory_records_validity(db):
    stamp = time.time() + 86400
    db.add_memory(
        "寒假计划", embedding=[], metadata={"chat_id": "G"}, valid_until=stamp
    )
    assert db.get_memory(1)["metadata"][VALID_UNTIL_KEY] == pytest.approx(stamp)


def test_summarize_writes_validity(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: False)

    class _Resp:
        content = (
            "[重要度:0.5] [情绪:0.1] [时效:2026-11-20] [人物ID:1] [聊天ID:9] 明天要上学"
        )

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        async def call_agent(self, *_a, **_k):
            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())

    class _Node:
        sender = "1"
        time = "10:00"
        message = "明天要上学"

    class _His:
        chat_id = "9"
        history = [_Node()]  # noqa: RUF012

    asyncio.run(mod.MemoryManager().summarize("9", _His()))
    row = db.get_memory(1)
    stamp = row["metadata"][VALID_UNTIL_KEY]
    after = datetime.datetime.fromtimestamp(stamp)
    assert (after.year, after.month, after.day) == (2026, 11, 20)
    assert "时效" not in row["content"]
