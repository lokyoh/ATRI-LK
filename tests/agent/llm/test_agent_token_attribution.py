"""S6：用量归因。

``tokens`` 表要能回答「哪个会话、哪个用户、哪个使用点花了多少」；旧库自动
补列且历史行可读。embedding / TTS 没有供应商 usage，按输入估算并标 estimated。
"""

import sqlite3
from pathlib import Path

import pytest

from ATRI.system.agent.llm import usage as usage_ctx
from ATRI.system.agent.llm.model import (
    LLMManager,
    LLMModel,
    LLMResponse,
    ModelType,
)
from ATRI.system.agent.llm.token import (
    ModelTokenUsageManager,
    TokenUsage,
)


class _FakeMTYM:
    def __init__(self):
        self.calls: list[tuple[tuple, dict]] = []

    def add_usage(self, *args, **kwargs):
        self.calls.append((args, kwargs))


@pytest.fixture()
def tokens(tmp_path, monkeypatch):
    monkeypatch.setattr("ATRI.utils.sqlite.DB_DIR", tmp_path)
    return ModelTokenUsageManager("tokens_test.db")


def _runtime_model(name: str, call_func) -> LLMModel:
    return LLMModel(
        name=name,
        model=name,
        endpoint="https://example.invalid/v1",
        api_key="k",
        call_func=call_func,
    )


def test_manager_is_lazy_and_does_not_touch_database_on_import(tmp_path, monkeypatch):
    monkeypatch.setattr("ATRI.utils.sqlite.DB_DIR", tmp_path)
    ModelTokenUsageManager("never_used.db")
    assert not (tmp_path / "never_used.db").exists()


def test_old_tokens_table_gets_attribution_columns(tmp_path, monkeypatch):
    monkeypatch.setattr("ATRI.utils.sqlite.DB_DIR", tmp_path)
    # 先造一个 v0 的旧表，再让管理器执行 0 → 1 迁移。
    old_db = tmp_path / "legacy.db"
    with sqlite3.connect(old_db) as conn:
        conn.execute(
            "CREATE TABLE tokens ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " model_name TEXT NOT NULL, event TEXT NOT NULL,"
            " prompt_tokens INT NOT NULL, output_tokens INT NOT NULL,"
            " cache_hit_tokens INT NOT NULL, created_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO tokens"
            " (model_name, event, prompt_tokens, output_tokens,"
            " cache_hit_tokens, created_at)"
            " VALUES ('old', 'e', 1, 2, 0, 0)"
        )
        conn.execute("CREATE TABLE TABLEVERSION (TABLENAME TEXT, VERSION INTEGER)")
        conn.execute("INSERT INTO TABLEVERSION VALUES ('tokens', 0)")

    legacy = ModelTokenUsageManager("legacy.db")
    legacy.add_usage(
        "new",
        "e",
        TokenUsage(prompt_tokens=3, output_tokens=4, cache_hit_tokens=0),
        chat_id="c1",
        user_id="u1",
        slot="chat",
    )

    data = legacy.get_all_usage()
    assert [item.name for item in data["old"]] == ["old"]
    assert data["old"][0].chat_id == ""
    row = data["new"][0]
    assert (row.chat_id, row.user_id, row.slot, row.estimated) == (
        "c1",
        "u1",
        "chat",
        False,
    )

    # 二次启动幂等：再建一个管理器不会重复 ALTER。
    again = ModelTokenUsageManager("legacy.db")
    again.add_usage(
        "new",
        "e",
        TokenUsage(prompt_tokens=1, output_tokens=1, cache_hit_tokens=0),
    )
    assert len(again.get_all_usage()["new"]) == 2


async def test_call_model_records_chat_user_and_slot(monkeypatch):
    fake = _FakeMTYM()
    monkeypatch.setattr("ATRI.system.agent.llm.model.MTYM", fake)

    async def call_func(model, content):
        return LLMResponse(
            content="ok",
            usage=TokenUsage(prompt_tokens=5, output_tokens=6, cache_hit_tokens=0),
        )

    manager = LLMManager()
    manager.register_model(_runtime_model("general", call_func), "general")

    with usage_ctx.bind("chat-1", "user-1"):
        await manager.call_model_by_type(
            ModelType.GENERAL, "hi", event="聊天", slot="chat"
        )

    args, kwargs = fake.calls[0]
    assert args[0] == "general"
    assert kwargs["chat_id"] == "chat-1"
    assert kwargs["user_id"] == "user-1"
    assert kwargs["slot"] == "chat"
    assert kwargs.get("estimated", False) is False


async def test_embedding_usage_is_estimated(monkeypatch):
    fake = _FakeMTYM()
    monkeypatch.setattr("ATRI.system.agent.llm.model.MTYM", fake)

    async def call_func(model, content):
        return LLMResponse(content=[[0.1, 0.2]])

    manager = LLMManager()
    manager.register_model(_runtime_model("embed", call_func), "embedding")

    with usage_ctx.bind("chat-1", "user-1"):
        await manager.call_model_by_type(
            ModelType.EMBEDDING, "你好世界hello", event="向量", slot="embedding"
        )

    _, kwargs = fake.calls[0]
    assert kwargs["estimated"] is True
    assert kwargs["slot"] == "embedding"
    usage = fake.calls[0][0][2]
    assert usage.prompt_tokens == 6  # 4 个汉字 + hello 的 2 个 token


async def test_tts_usage_is_estimated(monkeypatch):
    fake = _FakeMTYM()
    monkeypatch.setattr("ATRI.system.agent.llm.model.MTYM", fake)

    async def call_func(model, content):
        return LLMResponse(content=Path("voice.mp3"))

    manager = LLMManager()
    manager.register_model(_runtime_model("voice", call_func), "tts")

    await manager.call_model_by_type(ModelType.TTS, "你好", event="语音", slot="tts")

    _, kwargs = fake.calls[0]
    assert kwargs["estimated"] is True
    assert fake.calls[0][0][2].prompt_tokens == 2


async def test_usage_without_context_falls_back_to_empty_strings(monkeypatch):
    fake = _FakeMTYM()
    monkeypatch.setattr("ATRI.system.agent.llm.model.MTYM", fake)

    async def call_func(model, content):
        return LLMResponse(
            content="ok",
            usage=TokenUsage(prompt_tokens=1, output_tokens=1, cache_hit_tokens=0),
        )

    manager = LLMManager()
    manager.register_model(_runtime_model("general", call_func), "general")
    await manager.call_model_by_type(ModelType.GENERAL, "hi", slot="chat")

    _, kwargs = fake.calls[0]
    assert kwargs["chat_id"] == ""
    assert kwargs["user_id"] == ""
