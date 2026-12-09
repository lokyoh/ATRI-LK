"""自动回忆（第 4 项）：按当前消息预取少量长期记忆注入提示词。"""

import asyncio

import pytest

from ATRI.system.agent.agent.memory.database import MemoryDB


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("prefetch.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def _manager(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    return mod.memory_manager


def test_recall_returns_only_relevant(db, monkeypatch):
    manager = _manager(db, monkeypatch)
    db.add_memory("她很喜欢布丁", embedding=[1.0, 0.0], metadata={"chat_id": "G"})
    db.add_memory("今天天气不错", embedding=[0.0, 1.0], metadata={"chat_id": "G"})

    rows = asyncio.run(manager.recall_for_turn("布丁", "G", None))
    assert [row["content"] for row in rows] == ["她很喜欢布丁"]


def test_recall_respects_limit(db, monkeypatch):
    manager = _manager(db, monkeypatch)
    # 向量要拉开夹角，否则写入期的 0.9 近似合并会把五条压成一条。
    for index in range(5):
        db.add_memory(
            f"布丁{index}",
            embedding=[1.0, float(index)],
            metadata={"chat_id": "G"},
        )

    assert len(asyncio.run(manager.recall_for_turn("布丁", "G", None, limit=2))) == 2


def test_recall_keeps_chat_scope(db, monkeypatch):
    manager = _manager(db, monkeypatch)
    db.add_memory("A群的布丁", embedding=[1.0, 0.0], metadata={"chat_id": "A"})
    db.add_memory("B群的布丁", embedding=[0.1, 0.9], metadata={"chat_id": "B"})

    rows = asyncio.run(manager.recall_for_turn("布丁", "A", None))
    assert [row["content"] for row in rows] == ["A群的布丁"]


def test_recall_keeps_person_scope(db, monkeypatch):
    manager = _manager(db, monkeypatch)
    db.add_memory(
        "甲怕冷", embedding=[1.0, 0.0], metadata={"chat_id": "G"}, subject="1"
    )
    db.add_memory(
        "乙怕热", embedding=[0.0, 1.0], metadata={"chat_id": "G"}, subject="2"
    )

    rows = asyncio.run(manager.recall_for_turn("怕冷", "G", "1", min_similarity=0.0))
    assert [row["content"] for row in rows] == ["甲怕冷"]


def test_recall_swallows_errors(db, monkeypatch):
    """自动回忆失败不该让这一轮思考崩掉。"""
    manager = _manager(db, monkeypatch)

    async def boom(*_a, **_k):
        raise RuntimeError("向量服务挂了")

    monkeypatch.setattr(manager, "get_memories", boom)
    assert asyncio.run(manager.recall_for_turn("布丁", "G", None)) == []


def test_recall_empty_query(db, monkeypatch):
    manager = _manager(db, monkeypatch)
    db.add_memory("布丁", embedding=[1.0, 0.0], metadata={"chat_id": "G"})
    assert asyncio.run(manager.recall_for_turn("   ", "G", None)) == []


def test_prefetch_is_off_by_default(monkeypatch):
    from ATRI.system.agent.brain import thinking

    monkeypatch.setattr(thinking.config, "get", lambda key, default=None: False)
    assert asyncio.run(thinking._prefetch_memory("G", "1", "布丁")) == ""


def test_prefetch_renders_when_enabled(db, monkeypatch):
    from ATRI.system.agent.brain import thinking

    manager = _manager(db, monkeypatch)
    db.add_memory(
        "[人物ID:1] [群ID:G] 丈夫喜欢布丁",
        embedding=[1.0, 0.0],
        metadata={"chat_id": "G"},
    )

    monkeypatch.setattr(thinking.config, "get", lambda key, default=None: True)
    monkeypatch.setattr(thinking, "_prefetch_memory", thinking._prefetch_memory)
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "memory_manager", manager)

    text = asyncio.run(thinking._prefetch_memory("G", "1", "布丁"))
    assert "喜欢布丁" in text
    assert "人物ID" not in text
    assert "群ID" not in text


def test_prefetch_survives_empty_result(db, monkeypatch):
    from ATRI.system.agent.brain import thinking

    _manager(db, monkeypatch)
    monkeypatch.setattr(thinking.config, "get", lambda key, default=None: True)
    assert asyncio.run(thinking._prefetch_memory("G", "1", "完全无关的内容")) == ""
