"""记忆归并（第 6 项）：把攒久了的同类记忆压成少数几条。"""

import asyncio

import pytest

from ATRI.system.agent.agent.memory.database import CONSOLIDATED_KEY, MemoryDB


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("consolidate.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def _seed(db, count, chat="G", subject="1", age_days=30):
    for index in range(count):
        row = db.add_memory(
            f"[人物ID:{subject}] 第{index}件旧事",
            embedding=[],
            metadata={"chat_id": chat},
            subject=subject,
        )
        db._table.update(
            {"created_at": row["created_at"] - age_days * 86400}, {"id": row["id"]}
        )


def test_groups_reach_min_size(db):
    _seed(db, 8)
    groups = db.unconsolidated_groups(min_size=8, limit=5, min_age_days=7)
    assert len(groups) == 1
    assert groups[0]["subject"] == "1"
    assert len(groups[0]["memories"]) == 8


def test_small_groups_are_skipped(db):
    _seed(db, 3)
    assert db.unconsolidated_groups(min_size=8, limit=5, min_age_days=7) == []


def test_too_young_memories_are_skipped(db):
    _seed(db, 8, age_days=0)
    assert db.unconsolidated_groups(min_size=8, limit=5, min_age_days=7) == []


def test_groups_are_split_by_chat(db):
    _seed(db, 8, chat="A")
    _seed(db, 8, chat="B")
    groups = db.unconsolidated_groups(min_size=8, limit=5, min_age_days=7)
    assert {g["chat_id"] for g in groups} == {"A", "B"}


def test_groups_are_split_by_subject(db):
    _seed(db, 8, subject="1")
    _seed(db, 8, subject="2")
    groups = db.unconsolidated_groups(min_size=8, limit=5, min_age_days=7)
    assert {g["subject"] for g in groups} == {"1", "2"}


def test_limit_is_respected(db):
    for chat in ("A", "B", "C"):
        _seed(db, 8, chat=chat)
    assert len(db.unconsolidated_groups(min_size=8, limit=2, min_age_days=7)) == 2


def test_mark_consolidated_hides_from_retrieval(db):
    _seed(db, 8)
    ids = [
        item["id"]
        for item in db.unconsolidated_groups(8, 5, min_age_days=7)[0]["memories"]
    ]
    db.mark_consolidated(ids, summary_id=999, round_tag="2026-01-01")

    assert db.unconsolidated_groups(min_size=2, limit=5) == []
    meta = db.get_memory(ids[0])["metadata"]
    assert meta[CONSOLIDATED_KEY] == 999
    assert meta["consolidated_at"] == "2026-01-01"


def test_consolidated_rows_leave_lexical_search(db):
    _seed(db, 3)
    ids = [item["id"] for item in db.unconsolidated_groups(2, 5)[0]["memories"]]
    db.mark_consolidated(ids, summary_id=999)

    assert db.query_by_lexical("旧事", chat_id="G", subject="1") == []


def test_consolidated_rows_leave_vector_search(db):
    db.add_memory("旧事", embedding=[1.0, 0.0], metadata={"chat_id": "G"}, subject="1")
    db.mark_consolidated([1], summary_id=999)

    assert db.query_by_vector([1.0, 0.0], top_k=5, chat_id="G", subject="1") == []


def test_data_is_kept_not_deleted(db):
    _seed(db, 3)
    ids = [item["id"] for item in db.unconsolidated_groups(2, 5)[0]["memories"]]
    db.mark_consolidated(ids, summary_id=999)
    assert db.get_memory(ids[0]) is not None


def test_parse_memory_line():
    from ATRI.system.agent.agent.memory.manage import _parse_memory_line

    parsed = _parse_memory_line("[重要度:0.6] [情绪:-0.4] 她怕冷")
    assert parsed[:3] == (0.6, -0.4, "她怕冷")
    assert parsed[3] == 0.0

    assert _parse_memory_line("没有格式") == (0.0, 0.0, "", 0.0)


def test_parse_memory_line_reads_validity():
    from ATRI.system.agent.agent.memory.manage import _parse_memory_line

    parsed = _parse_memory_line("[重要度:0.5] [情绪:0.1] [时效:2026-11-20] 明天要上学")
    assert parsed[2] == "明天要上学"
    # 过期时间落在当天最后一刻，不会早关一天
    import datetime

    end = datetime.datetime.fromtimestamp(parsed[3])
    assert (end.year, end.month, end.day) == (2026, 11, 20)
    assert end.hour == 23


def test_parse_memory_line_ignores_bad_date():
    from ATRI.system.agent.agent.memory.manage import _parse_memory_line

    parsed = _parse_memory_line("[重要度:0.5] [时效:2026-13-45] 内容")
    assert parsed[3] == 0.0


def test_consolidate_writes_summary_and_marks_originals(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return "", ""

        async def call_agent(self, *_a, **_k):
            class _Resp:
                content = "[重要度:0.7] [情绪:0.2] 她怕冷，冬天总要多穿"

            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    # 归并只需要 atri-memory；向量留给单独一条路径，这里不伪装嵌入模型。
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: False)
    monkeypatch.setattr(mod, "CONSOLIDATE_MIN_SIZE", 2)
    monkeypatch.setattr(mod, "CONSOLIDATE_MIN_AGE_DAYS", 0.0)
    _seed(db, 4)

    absorbed = asyncio.run(mod.consolidate_memories())
    assert absorbed >= 2

    rows = db.all_memories()
    summaries = [row for row in rows if not row["metadata"].get(CONSOLIDATED_KEY)]
    assert summaries, "应当写出一条新的概括记忆"
    assert summaries[0]["content"].endswith("她怕冷，冬天总要多穿")


def test_consolidate_is_noop_without_memory_model(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    monkeypatch.setattr(mod.llm_manager, "has_slot", lambda *_: False)

    _seed(db, 8)
    assert asyncio.run(mod.consolidate_memories()) == 0
