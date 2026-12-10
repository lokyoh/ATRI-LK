"""记忆链的三处修复：按内容删、强化校验归属、合并标记不外泄。"""

import asyncio

import pytest

USER_A = "990002001"


@pytest.fixture(autouse=True)
def registered():
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()


@pytest.fixture(autouse=True)
def cleanup():
    from ATRI.system.agent.agent.database import user_table

    def _drop():
        user_table.delete((("ID",), (USER_A,)))

    _drop()
    yield
    _drop()


def _call(func, sender_id="", **kwargs):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )

    data = FunctionCallingData(
        sender_id=sender_id, chat_id="", sender=None, data=dict(kwargs)
    )
    cls = FunctionCallingManager.function_calling[func]
    return asyncio.run(cls.call(data))


def _memories(uid):
    from ATRI.system.agent.agent.user import get_user_info

    return get_user_info(uid).memory


# --------------------------------------------------------- C1 按内容删


def test_remember_adds_with_timestamp():
    _call("remember", sender_id=USER_A, mem="喜欢吃布丁")

    memories = _memories(USER_A)

    assert len(memories) == 1
    assert "喜欢吃布丁" in memories[0]


def test_remember_deletes_by_content():
    """del 原来是列表下标，但渲染时没有序号——模型只能按内容指认。"""
    _call("remember", sender_id=USER_A, mem="喜欢吃布丁")
    _call("remember", sender_id=USER_A, mem="养了两只猫")

    text = "".join(
        str(x) for x in _call("remember", sender_id=USER_A, **{"del": "布丁"})
    )

    assert "已忘记 1 条" in text
    memories = _memories(USER_A)
    assert len(memories) == 1
    assert "猫" in memories[0]


def test_remember_delete_reports_miss():
    _call("remember", sender_id=USER_A, mem="喜欢吃布丁")

    text = "".join(
        str(x) for x in _call("remember", sender_id=USER_A, **{"del": "完全不存在的"})
    )

    assert "没有找到" in text
    assert len(_memories(USER_A)) == 1


def test_remember_delete_needs_two_chars():
    """一个常见字匹配面太大，直接拒掉，避免一次清空。"""
    _call("remember", sender_id=USER_A, mem="喜欢吃布丁")
    _call("remember", sender_id=USER_A, mem="养了两只猫")

    text = "".join(str(x) for x in _call("remember", sender_id=USER_A, **{"del": "的"}))

    assert "至少 2 个字" in text
    assert len(_memories(USER_A)) == 2


def test_remember_delete_ignores_timestamp_prefix():
    """记忆正文带日期前缀与情绪标记，匹配要对「剥掉标记后的正文」做。"""
    _call("remember", sender_id=USER_A, mem="今天被夸了", emotion=0.8)

    text = "".join(
        str(x) for x in _call("remember", sender_id=USER_A, **{"del": "被夸"})
    )

    assert "已忘记 1 条" in text
    assert _memories(USER_A) == []


# --------------------------------------------------------- C2 强化归属


@pytest.fixture()
def memory_db(tmp_path, monkeypatch):
    import ATRI.utils.sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "DB_DIR", tmp_path)
    from ATRI.system.agent.agent.memory import manage
    from ATRI.system.agent.agent.memory.database import MemoryDB

    db = MemoryDB("scope.db")
    monkeypatch.setattr(manage.memory_manager, "database", db)
    try:
        yield db
    finally:
        db.close()


def test_access_memory_rejects_other_chat(memory_db):
    from ATRI.system.agent.agent.memory.manage import memory_manager

    row = memory_db.add_memory("群里的事", [], metadata={"chat_id": "A"})

    got = asyncio.run(memory_manager.access_memory({"id": row["id"]}, 0.1, chat_id="B"))

    assert got is None
    assert memory_db.get_memory(row["id"])["importance"] == pytest.approx(
        row["importance"]
    )


def test_access_memory_allows_same_chat(memory_db):
    from ATRI.system.agent.agent.memory.manage import memory_manager

    row = memory_db.add_memory(
        "群里的事", [], metadata={"chat_id": "A"}, importance=0.5
    )

    got = asyncio.run(memory_manager.access_memory({"id": row["id"]}, 0.2, chat_id="A"))

    assert got is not None
    assert got["importance"] == pytest.approx(0.7)


def test_access_memory_allows_global_and_self(memory_db):
    """读不出归属的当全局；subject=self 的跨主体放行（但同会话）。"""
    from ATRI.system.agent.agent.memory.manage import memory_manager

    global_row = memory_db.add_memory("全局的事", [], metadata={})
    self_row = memory_db.add_memory(
        "我自己的事", [], metadata={"chat_id": "A", "subject": "self"}
    )

    assert (
        asyncio.run(
            memory_manager.access_memory({"id": global_row["id"]}, 0.1, chat_id="B")
        )
        is not None
    )
    # self 的跨主体放行，但不跨会话——与 query_by_vector 的过滤顺序一致。
    assert (
        asyncio.run(
            memory_manager.access_memory(
                {"id": self_row["id"]}, 0.1, chat_id="A", subject=USER_A
            )
        )
        is not None
    )
    assert (
        asyncio.run(
            memory_manager.access_memory(
                {"id": self_row["id"]}, 0.1, chat_id="B", subject=USER_A
            )
        )
        is None
    )


# --------------------------------------------------------- C3 合并标记


def test_strip_timestamp_removes_merge_mark():
    from ATRI.system.agent.agent.memory.persona import strip_timestamp

    assert strip_timestamp("她喜欢布丁\n[MERGED]\n她又说喜欢布丁") == (
        "她喜欢布丁\n她又说喜欢布丁"
    )


def test_render_memories_has_no_merge_mark():
    from ATRI.system.agent.agent.memory.persona import render_memories

    text = render_memories("小明", ["她怕冷\n[MERGED]\n她特别怕冷"])

    assert "[MERGED]" not in text
    assert "她怕冷" in text
