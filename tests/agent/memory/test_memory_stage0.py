"""阶段 0：没有 embedding 模型时记忆仍能写入、遗忘、检索。"""

import asyncio
import time

import pytest

from ATRI.system.agent.agent.memory.database import MemoryDB, _query_tokens


@pytest.fixture()
def db(tmp_path, monkeypatch):
    r"""sqlite.py 里 \`from ... import DB_DIR\` 是模块级绑定，必须打在它身上。"""
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    memory_db = MemoryDB("stage0.db")
    try:
        yield memory_db
    finally:
        memory_db.close()


def test_tokens_split_cjk_and_ascii():
    tokens = _query_tokens("布丁 fav / 在做什么？")
    assert "布丁" in tokens
    assert "fav" in tokens
    assert all(len(token) >= 2 for token in tokens)


def test_tokens_are_deduped_and_bounded():
    tokens = _query_tokens("布丁布丁布丁")
    assert len(tokens) == len(set(tokens))
    assert len(tokens) <= 12


def test_lexical_search_finds_without_vector(db):
    db.add_memory("用户很喜欢布丁", embedding=[], metadata={"chat_id": "456"})
    db.add_memory("今天聊了天气", embedding=[], metadata={"chat_id": "456"})

    rows = db.query_by_lexical("布丁", top_k=3, chat_id="456")
    assert [row["content"] for row in rows] == ["用户很喜欢布丁"]
    assert 0 < rows[0]["similarity"] <= 1


def test_lexical_respects_chat_scope(db):
    db.add_memory("布丁在A群说过", embedding=[], metadata={"chat_id": "A"})
    db.add_memory("布丁在B群说过", embedding=[], metadata={"chat_id": "B"})

    assert [r["content"] for r in db.query_by_lexical("布丁", chat_id="A")] == [
        "布丁在A群说过"
    ]


def test_lexical_respects_subject(db):
    db.add_memory("布丁属于甲", embedding=[], metadata={"chat_id": "A", "subject": "1"})
    db.add_memory("布丁属于乙", embedding=[], metadata={"chat_id": "A", "subject": "2"})

    rows = db.query_by_lexical("布丁", chat_id="A", subject="1")
    assert [r["content"] for r in rows] == ["布丁属于甲"]


def test_lexical_prefers_recent_importance(db):
    now = time.time()
    db.add_memory("布丁旧闻", embedding=[], metadata={"chat_id": "A"}, importance=0.1)
    db.add_memory("布丁新闻", embedding=[], metadata={"chat_id": "A"}, importance=0.9)
    rows = db.query_by_lexical("布丁", chat_id="A", top_k=2)
    assert rows[0]["content"] == "布丁新闻"
    assert all(r["created_at"] <= now + 5 for r in rows)


def test_lexical_ignores_embedding_only_rows(db):
    """只有向量的旧行不该被关键词召回——它本来就没有该匹配的词。"""
    db.add_memory("完全不相关的句子", embedding=[], metadata={"chat_id": "A"})
    assert db.query_by_lexical("布丁", chat_id="A") == []


def test_empty_query_returns_nothing(db):
    db.add_memory("布丁", embedding=[], metadata={"chat_id": "A"})
    assert db.query_by_lexical("", chat_id="A") == []
    assert db.query_by_lexical("？", chat_id="A") == []


def test_manage_layer_falls_back_without_embedding(db, monkeypatch):
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    manager = mod.MemoryManager()
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: False)

    db.add_memory("布丁很好吃", embedding=[], metadata={"chat_id": "789"})
    rows = asyncio.run(manager.get_memories("布丁", 3, chat_id="789"))
    assert [r["content"] for r in rows] == ["布丁很好吃"]
    assert "embedding" not in rows[0]


def test_summarize_writes_without_embedding(db, monkeypatch):
    """没有向量模型时拆解仍然是「写进去了」，而不是整批丢掉。"""
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "_has_embedding_model", lambda: False)
    monkeypatch.setattr(mod.llm_manager, "has_slot", lambda *_: True)

    class _Resp:
        content = "[重要度:0.6] [情绪:0.2] [人物ID:1] [聊天ID:789] 用户喜欢布丁"

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        async def call_agent(self, *_a, **_k):
            return _Resp()

    monkeypatch.setattr(mod, "llm_manager", _LlM())
    manager = mod.MemoryManager()

    class _Node:
        sender = "1"
        time = "10:00"
        message = "我喜欢布丁"

    class _His:
        chat_id = "789"
        history = [_Node()]  # noqa: RUF012

    count = asyncio.run(manager.summarize("789", _His()))
    assert count == 1
    rows = db.query_by_lexical("布丁", chat_id="789")
    # 内容里的 [人物ID] / [聊天ID] 标记刻意保留：chat_scope 靠它兜底解析归属。
    assert len(rows) == 1
    assert "用户喜欢布丁" in rows[0]["content"]
    # 关键词检索不解析 embedding，返回体里也就没有它。
    assert "embedding" not in rows[0]


def test_decay_runs_without_embedding(db, monkeypatch, tmp_path):
    """遗忘不再被 embedding 门控绑架。"""
    import ATRI.system.agent.agent.memory.manage as mod

    monkeypatch.setattr(mod, "MemoryDB", lambda *a, **k: db)
    monkeypatch.setattr(mod, "memory_manager", mod.MemoryManager())
    monkeypatch.setattr(mod.llm_manager, "has_slot", lambda *_: False)
    monkeypatch.setattr(mod.history_logger, "path", tmp_path)

    db.add_memory("布丁", embedding=[], metadata={"chat_id": "789"}, importance=0.9)
    before = db.get_memory(1)["importance"]
    asyncio.run(mod.summarize_memories())
    after = db.get_memory(1)["importance"]
    assert after <= before
