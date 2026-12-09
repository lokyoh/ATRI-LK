"""记忆「像人」三项修复：subject 归属、来源标签剥离、衰减游标分离。"""

import asyncio

import pytest

from ATRI.system.agent.agent.memory.database import (
    DECAY_CURSOR_KEY,
    SELF_SUBJECT,
    MemoryDB,
    public_view,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("human.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


# ---------------------------------------------------------------- subject


def test_subject_from_person_tag():
    from ATRI.system.agent.agent.memory.manage import _subject_of

    assert _subject_of("[重要度:0.5] [人物ID:123456] 用户喜欢布丁") == "123456"
    assert _subject_of("[人物ID: bot] 我自己说了一句") == SELF_SUBJECT
    assert _subject_of("没有人物标记的旧记忆") == ""


def test_summarize_records_subject(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: False)

    class _Resp:
        content = "[重要度:0.6] [情绪:0.3] [人物ID:2468] [聊天ID:100000001] 用户很怕冷"

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        async def call_agent(self, *_a, **_k):
            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())

    class _Node:
        sender = "2468"
        time = "10:00"
        message = "我好怕冷"

    class _His:
        chat_id = "100000001"
        history = [_Node()]  # noqa: RUF012

    asyncio.run(mod.MemoryManager().summarize("100000001", _His()))
    row = db.get_memory(1)
    assert row["metadata"]["subject"] == "2468"


def test_subject_isolates_people_in_same_chat(db):
    db.add_memory(
        "甲怕冷", embedding=[1.0, 0.0], metadata={"chat_id": "G"}, subject="1"
    )
    db.add_memory(
        "乙怕热", embedding=[1.0, 0.0], metadata={"chat_id": "G"}, subject="2"
    )

    rows = db.query_by_vector([1.0, 0.0], top_k=5, chat_id="G", subject="1")
    assert [row["content"] for row in rows] == ["甲怕冷"]


# ---------------------------------------------------------------- tags


def test_render_strips_source_tags():
    from ATRI.system.agent.agent.memory.persona import strip_timestamp

    raw = "[人物ID:2000000004] [群ID:100000001] 有人叫我一起打球"
    assert strip_timestamp(raw) == "有人叫我一起打球"


def test_render_strips_tags_with_chat_key():
    from ATRI.system.agent.agent.memory.persona import strip_timestamp

    assert strip_timestamp("[聊天ID:123] [人物ID:9] 她说想吃布丁") == "她说想吃布丁"


def test_render_keeps_plain_text_untouched():
    from ATRI.system.agent.agent.memory.persona import strip_timestamp

    assert strip_timestamp("今天好累") == "今天好累"


def test_rendered_memories_have_no_id_tags():
    from ATRI.system.agent.agent.memory.persona import render_memories

    text = render_memories(
        "小明", ["[人物ID:1] [群ID:2] 怕冷", "[人物ID:1] 喜欢吃布丁"]
    )
    assert "人物ID" not in text
    assert "群ID" not in text
    assert "怕冷" in text and "喜欢吃布丁" in text


def test_self_memories_strip_tags():
    from ATRI.system.agent.agent.memory.persona import render_self_memories

    text = render_self_memories(["[人物ID:bot] [群ID:2] 我被当成机器人"])
    assert "人物ID" not in text
    assert "我被当成机器人" in text


# ---------------------------------------------------------------- decay


def test_decay_does_not_touch_last_accessed(db):
    """衰减结算不能把「最近被想起」抹成同一时刻。"""
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"}, importance=0.9)
    before = db.get_memory(1)["last_accessed"]

    db.decay_all()
    after = db.get_memory(1)["last_accessed"]
    assert after == pytest.approx(before)


def test_decay_advances_cursor(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"}, importance=0.9)
    db.decay_all()
    assert db.get_memory(1)["metadata"][DECAY_CURSOR_KEY] > 0


def test_decay_is_incremental(db):
    """连续两次结算，第二次的区间应接近 0，不能重复衰减同一段时间。"""
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"}, importance=0.9)
    db.decay_all()
    first = db.get_memory(1)["importance"]
    db.decay_all()
    second = db.get_memory(1)["importance"]
    assert second == pytest.approx(first)


def test_access_refreshes_cursor_so_reinforcement_sticks(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"}, importance=0.5)
    former = db.get_memory(1)["created_at"]
    db._table.update({"created_at": former - 30 * 86400}, {"id": 1})

    db.access_memory(1, reinforce=0.3)
    row = db.get_memory(1)
    assert row["importance"] == pytest.approx(0.8)
    assert row["metadata"][DECAY_CURSOR_KEY] > 0

    db.decay_all()
    assert db.get_memory(1)["importance"] == pytest.approx(0.8, abs=1e-6)


def test_last_accessed_survives_decay_for_ranking(db):
    """真正被想起过的行，其 last_accessed 应当比从未被想起的更新。"""
    db.add_memory("常被想起", embedding=[], metadata={"chat_id": "A"})
    db.add_memory("没人想起", embedding=[], metadata={"chat_id": "A"})

    stale = db.get_memory(2)["created_at"] - 10 * 86400
    db._table.update({"last_accessed": stale}, {"id": 2})

    db.access_memory(1, reinforce=0.1)
    db.decay_all()

    recalled = db.get_memory(1)["last_accessed"]
    forgotten = db.get_memory(2)["last_accessed"]
    assert recalled > forgotten


def test_public_view_never_leaks_embedding(db):
    db.add_memory("布丁", embedding=[0.1, 0.2], metadata={"chat_id": "A"})
    view = public_view(db.get_memory(1))
    assert "embedding" not in view
    assert view["content"] == "布丁"


def test_person_scope_reads_metadata_first():
    from ATRI.system.agent.agent.memory.database import SELF_SUBJECT, person_scope

    assert person_scope({"subject": "123"}, "[人物ID:999] 内容") == "123"
    assert person_scope({}, "[人物ID:999] 内容") == "999"
    assert person_scope({}, "[人物ID:bot] 我自己的事") == SELF_SUBJECT
    assert person_scope({}, "没有标记的旧记忆") == ""
    assert person_scope(None, "") == ""


def test_historical_rows_are_isolated_by_person(db):
    """历史数据 subject 为空，靠内容里的 [人物ID] 兜底隔离。"""
    # 用不同的向量避开写入期的同主体冲突合并。
    db.add_memory("[人物ID:甲] 怕冷", embedding=[1.0, 0.0], metadata={"chat_id": "G"})
    db.add_memory("[人物ID:乙] 怕热", embedding=[0.0, 1.0], metadata={"chat_id": "G"})

    rows = db.query_by_vector([1.0, 0.0], top_k=5, chat_id="G", subject="甲")
    assert [row["content"] for row in rows] == ["[人物ID:甲] 怕冷"]


def test_historical_rows_isolated_in_lexical(db):
    db.add_memory("[人物ID:甲] 喜欢布丁", embedding=[], metadata={"chat_id": "G"})
    db.add_memory("[人物ID:乙] 喜欢布丁", embedding=[], metadata={"chat_id": "G"})

    rows = db.query_by_lexical("布丁", chat_id="G", subject="乙")
    assert [row["content"] for row in rows] == ["[人物ID:乙] 喜欢布丁"]


def test_self_tagged_row_still_visible_to_everyone(db):
    db.add_memory("[人物ID:甲] 怕冷", embedding=[1.0, 0.0], metadata={"chat_id": "G"})
    db.add_memory(
        "[人物ID:bot] 我也觉得冷", embedding=[0.0, 1.0], metadata={"chat_id": "G"}
    )

    rows = db.query_by_vector([0.0, 1.0], top_k=5, chat_id="G", subject="乙")
    assert [row["content"] for row in rows] == ["[人物ID:bot] 我也觉得冷"]
