"""记忆的会话隔离，以及主动开口取材的来源。

两件事要分开看：

1. **检索**（`query_by_vector`）必须按会话隔离：记忆表里有各群的内容，检索时
   把别群的召回来就是串群。旧数据的 metadata 是 ``{"group_id": ...}``（键名
   改过，没有回填），只读 ``chat_id`` 会把它当成「全局」放行，所以统一走
   `memory.database.chat_scope`。
2. **主动开口**只用自我记忆（`self_memory`），不再从记忆表挑素材：那批记忆是
   过去某天的总结，日期一久，冷不丁提起来反而突兀。
"""

import pytest

# ---------------------------------------------------------------- 归属解析


def _scope(meta, content):
    from ATRI.system.agent.agent.memory.database import chat_scope

    return chat_scope(meta, content)


def test_current_schema_uses_chat_id():
    assert _scope({"chat_id": "111"}, "随便什么内容") == "111"


def test_legacy_schema_uses_group_id():
    """旧版本元数据写的是 group_id，必须也能认出来。"""
    assert _scope({"group_id": "222"}, "随便什么内容") == "222"


def test_chat_id_takes_priority_over_group_id():
    assert _scope({"chat_id": "111", "group_id": "222"}, "") == "111"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("[人物ID:1] [聊天ID:100000002] 某件事", "100000002"),
        ("[人物ID:1] [群ID:100000003] 某件事", "100000003"),
        ("[聊天ID: abc ] 带空格的写法", "abc"),
        ("没有标记的内容", ""),
        ("", ""),
    ],
)
def test_content_tag_fallback(content, expected):
    assert _scope({}, content) == expected


def test_unknown_source_returns_empty():
    """元数据为空且内容无标记 —— 没有会话归属。"""
    assert _scope({}, "一条来历不明的记忆") == ""


# ------------------------------------------- 检索：旧格式同样不能跨群召回

_FAKE_COLS = 8


def _fake_row(mid, content, metadata, embedding=None):
    """按 select_all 的列序造一行：(id, content, embedding, importance,
    decay_rate, metadata, created_at, last_accessed)。"""
    import json as _json

    return (
        mid,
        content,
        _json.dumps(embedding if embedding is not None else [1.0, 0.0]),
        1.0,
        0.0,
        _json.dumps(metadata, ensure_ascii=False) if metadata is not None else "{}",
        0.0,
        0.0,
    )


def _db_with_rows(rows):
    from ATRI.system.agent.agent.memory.database import MemoryDB

    class FakeTable:
        @staticmethod
        def select_all():
            return rows

    db = MemoryDB.__new__(MemoryDB)
    db._table = FakeTable()
    return db


def _query(db, chat_id):
    return db.query_by_vector([1.0, 0.0], top_k=10, apply_decay=False, chat_id=chat_id)


def test_retrieval_skips_legacy_group_id_row_of_other_group():
    """旧数据的 metadata 只有 group_id —— 检索时也必须按群隔离。"""
    db = _db_with_rows([_fake_row(1, "别群的旧记忆", {"group_id": "100000002"})])

    assert _query(db, "100000001") == []


def test_retrieval_keeps_legacy_row_of_own_group():
    db = _db_with_rows([_fake_row(1, "本群的旧记忆", {"group_id": "100000001"})])

    hits = _query(db, "100000001")

    assert [h["content"] for h in hits] == ["本群的旧记忆"]


def test_retrieval_skips_content_tagged_row_of_other_group():
    """元数据丢了，但内容里还留着 [聊天ID:] —— 同样按它隔离。"""
    db = _db_with_rows([_fake_row(1, "[人物ID:1] [聊天ID:100000002] 别群的事", {})])

    assert _query(db, "100000001") == []


def test_retrieval_keeps_true_global_memory():
    """真正的全局记忆（无任何归属标记）仍要能被召回——收紧不等于全禁。"""
    db = _db_with_rows([_fake_row(1, "她自己的经历", {})])

    hits = _query(db, "100000001")

    assert [h["content"] for h in hits] == ["她自己的经历"]


# ------------------------------------- 主动开口：只从自我记忆取材


def _install_self(monkeypatch, memories):
    from ATRI.system.agent.agent import user

    monkeypatch.setattr(user, "get_self_memories", lambda: list(memories))


def _install_memories(monkeypatch, rows):
    from ATRI.system.agent.agent.memory import manage

    class FakeDatabase:
        @staticmethod
        def all_memories():
            return rows

    class FakeManager:
        database = FakeDatabase()

    monkeypatch.setattr(manage, "memory_manager", FakeManager())


@pytest.fixture(autouse=True)
def _no_schedule(monkeypatch):
    """默认把「当天日程」这条素材来源摘掉。

    它是自我记忆之外的兜底来源；不摘掉的话，这些用例会去读开发机上的
    真实生活数据，结果随机器而变。需要这条来源的用例自己再装。
    """
    from ATRI.system.agent.agent import initiative_start

    monkeypatch.setattr(initiative_start, "_schedule_entries", lambda: [])


def test_pick_opening_uses_self_memory(monkeypatch):
    from ATRI.system.agent.agent import initiative_start
    from ATRI.system.agent.agent.memory.persona import tag_emotion

    _install_self(monkeypatch, [tag_emotion("今天被说成机器人，有点难过", 0.9)])
    monkeypatch.setattr(initiative_start, "_load_spoken", lambda: [])

    opening = initiative_start.pick_opening()

    assert opening is not None
    assert "机器人" in opening.text


def test_pick_opening_no_longer_takes_memory_table(monkeypatch):
    """记忆表里就算有高情绪条目，也不再拿来主动开口。"""
    from ATRI.system.agent.agent import initiative_start
    from ATRI.system.agent.agent.memory.database import EMOTION_KEY

    rows = [
        {
            "content": "[人物ID:2000000003] [聊天ID:100000002] 今天有点累",
            "metadata": {"chat_id": "100000002", EMOTION_KEY: 1.0},
        }
    ]
    _install_self(monkeypatch, [])
    _install_memories(monkeypatch, rows)
    monkeypatch.setattr(initiative_start, "_load_spoken", lambda: [])

    assert initiative_start.pick_opening() is None


def test_pick_opening_without_any_self_memory_is_silent(monkeypatch):
    """没有素材就安静，不硬凑。"""
    from ATRI.system.agent.agent import initiative_start

    _install_self(monkeypatch, [])
    _install_memories(monkeypatch, [])
    monkeypatch.setattr(initiative_start, "_load_spoken", lambda: [])

    assert initiative_start.pick_opening() is None


def test_self_memory_is_not_scope_limited(monkeypatch):
    """她自己的经历不按群隔离——带别群标记也照样能用。"""
    from ATRI.system.agent.agent import initiative_start
    from ATRI.system.agent.agent.memory.persona import tag_emotion

    _install_self(
        monkeypatch,
        [tag_emotion('[人物ID:1] [聊天ID:100000002] "爸，我不想死"', 0.9)],
    )

    opening = initiative_start._pick_from_self(set())

    assert opening is not None
    assert "爸，我不想死" in opening.text


def test_low_emotion_self_memory_is_skipped(monkeypatch):
    from ATRI.system.agent.agent import initiative_start
    from ATRI.system.agent.agent.memory.persona import tag_emotion

    _install_self(monkeypatch, [tag_emotion("今天天气不错", 0.1)])

    assert initiative_start._pick_from_self(set()) is None


def test_spoken_memory_is_not_repeated(monkeypatch):
    from ATRI.system.agent.agent import initiative_start
    from ATRI.system.agent.agent.memory.persona import strip_timestamp, tag_emotion

    text = tag_emotion("今天被说成机器人", 0.9)
    _install_self(monkeypatch, [text])
    spoken = {initiative_start._key_of(strip_timestamp(text))}

    assert initiative_start._pick_from_self(spoken) is None
