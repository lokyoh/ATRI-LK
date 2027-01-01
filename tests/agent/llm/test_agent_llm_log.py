"""Agent/LLM 模型输入输出独立日志。

覆盖：
1. 每次启动创建新的日志文件，并只保留最近 3 次启动的日志；
2. 文本按调用分块写入，包含模型、事件、耗时、Token 用量与输出；
3. 图片/音频只记录类型与长度，不写入 base64；
4. 失败调用同样写入错误信息；
5. 超长文本会被截断。
"""

from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def llm_log(tmp_path):
    import ATRI.system.agent.llm.log as module

    module.shutdown_llm_log()
    log_file = module.init_llm_log(tmp_path)
    assert log_file is not None
    yield module, tmp_path
    module.flush_llm_log()
    module.shutdown_llm_log()


def _read_log(root: Path) -> str:
    files = sorted(root.glob("llm-*.log"), key=lambda path: path.stat().st_mtime)
    assert files, "没有生成 llm 日志"
    return files[-1].read_text(encoding="utf-8")


def test_call_is_logged_as_text_block(llm_log):
    module, root = llm_log
    from ATRI.system.agent.llm.contents import LLMContents
    from ATRI.system.agent.llm.token import TokenUsage

    module.log_llm_call(
        model=SimpleNamespace(name="test/model", model="test-model-id"),
        model_type="chat",
        content=LLMContents().text("你好，亚托莉"),
        event="单元测试",
        duration=0.123,
        response="你好呀",
        usage=TokenUsage(prompt_tokens=3, output_tokens=4, cache_hit_tokens=0),
    )
    module.flush_llm_log()

    text = _read_log(root)
    assert "模型=test/model" in text
    assert "模型ID=test-model-id" in text
    assert "事件=单元测试" in text
    assert "耗时=0.123s" in text
    assert "输入=3 输出=4 缓存命中=0" in text
    assert "--- 输入 ---" in text
    assert "你好，亚托莉" in text
    assert "--- 输出 ---" in text
    assert "你好呀" in text


def test_media_is_summarized(llm_log):
    module, _ = llm_log
    from ATRI.system.agent.llm.contents import LLMContents

    content = LLMContents().text("看图").image("data:image/png;base64," + "A" * 500)
    text = module._render_content(content)

    assert "看图" in text
    assert "[image:" in text
    assert "AAAA" not in text


def test_messages_keep_roles(llm_log):
    module, _ = llm_log
    from ATRI.system.agent.llm.contents import LLMContents, LLMMessage, LLMMessages

    messages = (
        LLMMessages()
        .add_message(LLMMessage("system", LLMContents().text("规则")))
        .add_message(LLMMessage("user", LLMContents().text("问题")))
    )

    text = module._render_content(messages)
    assert "[system]\n规则" in text
    assert "[user]\n问题" in text


def test_failed_call_logs_error(llm_log):
    module, root = llm_log

    module.log_llm_call(
        model=SimpleNamespace(name="test/model", model="test-model-id"),
        model_type="chat",
        content="hi",
        event="失败测试",
        duration=1.5,
        error=ValueError("boom"),
    )
    module.flush_llm_log()

    text = _read_log(root)
    assert "失败: ValueError: boom" in text
    assert "--- 错误 ---" in text


def test_embedding_response_is_summarized(llm_log):
    module, _ = llm_log

    assert module._render_response([0.1] * 8) == "[embedding: 8 维]"
    assert (
        module._render_response([[0.1] * 8, [0.2] * 8]) == "[embeddings: 2 条，维度 8]"
    )


def test_long_text_is_truncated(llm_log):
    module, _ = llm_log

    text = module._render_content("x" * (module.MAX_TEXT_CHARS + 10))
    assert text.startswith("x" * 10)
    assert "已截断" in text


def test_multi_round_messages_log_only_new_content_in_order(llm_log):
    module, root = llm_log
    from ATRI.system.agent.llm.contents import (
        LLMContents,
        LLMMessage,
        LLMMessages,
    )

    model = SimpleNamespace(name="test/model", model="test-model-id")
    messages = LLMMessages()
    messages.add_message(LLMMessage("user", LLMContents().text("第一轮：初始对话")))
    module.log_llm_call(
        model=model,
        model_type="chat",
        content=messages,
        event="第1轮",
        duration=0.1,
        response="第一轮：输出",
    )
    messages.add_message(LLMMessage("assistant", LLMContents().text("第一轮：输出")))
    messages.add_message(LLMMessage("user", LLMContents().text("第二轮：新增反馈")))
    module.log_llm_call(
        model=model,
        model_type="chat",
        content=messages,
        event="第2轮",
        duration=0.1,
        response="第二轮：输出",
    )
    messages.add_message(LLMMessage("assistant", LLMContents().text("第二轮：输出")))
    messages.add_message(LLMMessage("user", LLMContents().text("第三轮：新增反馈")))
    module.log_llm_call(
        model=model,
        model_type="chat",
        content=messages,
        event="第3轮",
        duration=0.1,
        response="第三轮：输出",
    )
    module.flush_llm_log()

    text = _read_log(root)
    assert text.count("第一轮：初始对话") == 1
    assert text.count("第一轮：输出") == 1
    assert text.count("第二轮：新增反馈") == 1
    assert text.count("第二轮：输出") == 1
    assert text.count("第三轮：新增反馈") == 1
    assert text.count("第三轮：输出") == 1
    assert "[片段" not in text
    assert "[重复" not in text
    order = [
        "第一轮：初始对话",
        "第一轮：输出",
        "第二轮：新增反馈",
        "第二轮：输出",
        "第三轮：新增反馈",
        "第三轮：输出",
    ]
    positions = [text.index(item) for item in order]
    assert positions == sorted(positions)


def test_repeated_long_blocks_are_referenced_and_resolvable(llm_log):
    """第一次原样写；第二次写盘并标注；第三次只剩引用。"""
    module, _ = llm_log
    module._reset_dedup_fragments()
    block = "这是重复的长提示词内容。" * 40

    first = module._dedupe_repeated_blocks(block)
    second = module._dedupe_repeated_blocks(block)
    third = module._dedupe_repeated_blocks(block)

    assert first == block
    assert second == "[片段 #f1]\n"
    assert third == "[重复 #f1]\n"
    cache_dir = module._dedup.cache_dir
    assert (cache_dir / "f1.txt").read_text(encoding="utf-8") == block


def test_growing_block_only_logs_the_tail(llm_log):
    """多轮对话里不断变长的历史：只记新增部分。"""
    module, _ = llm_log
    module._reset_dedup_fragments()
    base = (
        "#历史聊天记录\n" + "2026-12-01 08:00 ATRI: 早安\n" * 20 + "#历史聊天记录结束"
    )

    assert module._dedupe_repeated_blocks(base) == base
    assert "[片段 #f1]" in module._dedupe_repeated_blocks(base)

    grown = base + "\n2026-12-02 08:00 ATRI: 今天去图书馆\n"
    text = module._dedupe_repeated_blocks(grown)
    assert text.startswith("[续写 #f2 ← #f1 +")
    assert "今天去图书馆" in text
    assert "2026-12-01 08:00 ATRI: 早安" not in text

    for day in range(3, 6):
        grown = grown + f"2026-12-0{day} 08:00 ATRI: 第 {day} 天\n"
        text = module._dedupe_repeated_blocks(grown)
        assert text.startswith("[续写 #f")
        assert f"第 {day} 天" in text
        assert "今天去图书馆" not in text


def test_one_off_blocks_do_not_consume_fragments(llm_log, monkeypatch):
    """只出现一次的块只进待定区，不会占满片段预算。"""
    module, _ = llm_log
    module._reset_dedup_fragments()
    monkeypatch.setattr(module, "DEDUP_MAX_PENDING", 4)

    for index in range(10):
        module._dedupe_repeated_blocks(f"第 {index} 段一次性的长内容。" * 20)

    assert module._dedup.fragments == {}
    assert len(module._dedup.pending) == 4

    repeated = "这条会重复出现。" * 40
    module._dedupe_repeated_blocks(repeated)
    assert module._dedupe_repeated_blocks(repeated).startswith("[片段 #f1]")
    assert module._dedupe_repeated_blocks(repeated) == "[重复 #f1]\n"


def test_fragment_budget_evicts_least_recently_used(llm_log, monkeypatch):
    """预算满了淘汰最久未用的，仍能继续去重。"""
    module, _ = llm_log
    module._reset_dedup_fragments()
    monkeypatch.setattr(module, "DEDUP_MAX_FRAGMENTS", 2)

    blocks = [f"{index} 号重复块。" * 40 for index in range(3)]
    for block in blocks:
        module._dedupe_repeated_blocks(block)
    for block in blocks:
        module._dedupe_repeated_blocks(block)

    assert len(module._dedup.fragments) == 2
    assert module._dedup.ids


def test_fragment_eviction_also_deletes_files(llm_log, monkeypatch):
    """内存淘汰要连带删盘：正文只写 tail，片段留着就只涨不减。"""
    module, _ = llm_log
    module._reset_dedup_fragments()
    monkeypatch.setattr(module, "DEDUP_MAX_FRAGMENTS", 2)

    blocks = [f"{index} 号重复块。" * 40 for index in range(3)]
    for block in blocks:
        module._dedupe_repeated_blocks(block)
    for block in blocks:
        module._dedupe_repeated_blocks(block)

    on_disk = {path.stem for path in module._dedup.cache_dir.glob("*.txt")}
    assert on_disk == set(module._dedup.ids.values())


def test_log_header_points_to_fragments_dir(llm_log):
    module, root = llm_log
    module.flush_llm_log()

    assert "-fragments" in _read_log(root)
    assert "[#fN]" in _read_log(root)


def test_repeated_short_text_is_not_replaced(llm_log):
    module, root = llm_log
    module._reset_dedup_fragments()
    text = "短文本" * 10

    assert module._dedupe_repeated_blocks(text) == text
    assert module._dedupe_repeated_blocks(text) == text


def test_reference_is_logged_between_calls(llm_log):
    module, root = llm_log
    from ATRI.system.agent.llm.contents import LLMContents

    repeated = "共享系统提示词内容。" * 40
    for event in ("第一次", "第二次", "第三次"):
        module.log_llm_call(
            model=SimpleNamespace(name="test/model", model="test-model-id"),
            model_type="chat",
            content=LLMContents().text(repeated),
            event=event,
            duration=0.1,
            response="ok",
        )
    module.flush_llm_log()

    text = _read_log(root)
    assert text.count("[片段 #f1]") == 1
    assert text.count("[重复 #f1]") == 1
    assert repeated in text


def test_keep_latest_three_runs(tmp_path):
    import ATRI.system.agent.llm.log as module

    for index in range(4):
        run_id = f"20261027-11070{index}"
        (tmp_path / f"llm-{run_id}.log").write_text("x", encoding="utf-8")
        (tmp_path / f"llm-{run_id}-fragments").mkdir()

    module._prune_runs(tmp_path)

    remaining = sorted(path.name for path in tmp_path.glob("llm-*.log"))
    assert remaining == [
        "llm-20261027-110701.log",
        "llm-20261027-110702.log",
        "llm-20261027-110703.log",
    ]
    assert sorted(path.name for path in tmp_path.glob("*-fragments")) == [
        "llm-20261027-110701-fragments",
        "llm-20261027-110702-fragments",
        "llm-20261027-110703-fragments",
    ]


def test_rotated_files_belong_to_their_run(tmp_path):
    import ATRI.system.agent.llm.log as module

    names = [
        "llm-20261027-110700.log",
        "llm-20261027-110700.2026-10-27_11-10-00_000000.log",
        "llm-20261027-110701.log",
        "llm-20261027-110702.log",
        "llm-20261027-110703.log",
    ]
    for name in names:
        (tmp_path / name).write_text("x", encoding="utf-8")
    for run_id in ("20261027-110700", "20261027-110701"):
        (tmp_path / f"llm-{run_id}-fragments").mkdir()

    module._prune_runs(tmp_path)

    remaining = sorted(path.name for path in tmp_path.glob("llm-*.log"))
    assert remaining == [
        "llm-20261027-110701.log",
        "llm-20261027-110702.log",
        "llm-20261027-110703.log",
    ]
    assert not (tmp_path / "llm-20261027-110700-fragments").exists()
    assert (tmp_path / "llm-20261027-110701-fragments").exists()


def test_main_log_filter_skips_llm_records():
    from ATRI.log import LLM_LOG_EXTRA, LoguruNameDealer

    record = {
        "extra": {LLM_LOG_EXTRA: True},
        "name": "ATRI.system.agent.llm.log",
    }
    assert LoguruNameDealer()(record) is False


def test_main_sinks_ignore_llm_records():
    """主日志的全部 sink（stdout 与 info/warning/error/debug 文件）都必须过滤 llm_io 记录。

    否则模型完整输入输出会写进 data/logs/info 与 data/logs/debug。
    """
    from loguru import logger

    import ATRI.system.agent.llm.log as llm_module
    from ATRI.log import LLM_LOG_EXTRA

    record = {"extra": {LLM_LOG_EXTRA: True}, "name": "agent.llm.log"}
    leaked = []
    for sink_id, handler in logger._core.handlers.items():
        if sink_id == llm_module._sink_id:
            continue
        sink_filter = handler._filter
        if sink_filter is not None and sink_filter(record) is False:
            continue
        leaked.append((sink_id, handler._name))
    assert not leaked, f"以下 sink 未过滤 LLM 记录: {leaked}"


def test_name_dealer_is_idempotent():
    """record 会被多个 sink 依次处理，短名转换必须幂等。"""
    from ATRI.log import LoguruNameDealer

    dealer = LoguruNameDealer()
    record = {"extra": {}, "name": "nonebot.plugin.manager"}
    assert dealer(record) is not False
    assert record["name"] == "plugin.manager"
    assert dealer(record) is not False
    assert record["name"] == "plugin.manager"

    record = {"extra": {}, "name": "agent.llm.model"}
    assert dealer(record) is not False
    assert record["name"] == "agent"
    assert dealer(record) is not False
    assert record["name"] == "agent"


@pytest.mark.asyncio
async def test_manager_writes_success_and_failure(llm_log):
    module, root = llm_log
    from ATRI.system.agent.llm.model import LLMManager, LLMResponse

    class FakeModel:
        name = "fake/model"
        model = "fake-id"

        async def call(self, content, **kwargs):
            return LLMResponse(content="pong")

    class FailModel:
        name = "fail/model"
        model = "fail-id"

        async def call(self, content, **kwargs):
            raise RuntimeError("boom")

    manager = LLMManager()
    await manager.call_model(FakeModel(), "ping", "集成测试")
    with pytest.raises(RuntimeError):
        await manager.call_model(FailModel(), "ping", "集成测试")
    module.flush_llm_log()

    text = _read_log(root)
    assert "模型=fake/model" in text
    assert "--- 输出 ---" in text
    assert "pong" in text
    assert "失败: RuntimeError: boom" in text
