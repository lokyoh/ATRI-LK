"""聊天输出流：解析、渲染、Outbox（计划 3.5）。"""

import asyncio
import json

import pytest

from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob
from ATRI.system.agent.agent.reply_pipeline import (
    dedupe,
    parse_face,
    parse_markdown,
    parse_messages,
    reset_recent,
    sanitize,
    split,
)


@pytest.fixture(autouse=True)
def _clean_recent():
    reset_recent()
    yield
    reset_recent()


# ------------------------------------------------------------ 清洗与分条


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ATRI: 你好呀", "你好呀"),
        ("亚托莉：今天好累", "今天好累"),
        ("（笑）真的假的", "真的假的"),
        ("*点头* 唔", "唔"),
        ("## 标题\n正文", "标题\n正文"),
        ("- 第一条\n- 第二条", "第一条\n第二条"),
        ("“带引号的话”", "带引号的话"),
    ],
)
def test_sanitize_removes_prefixes_and_marks(raw, expected):
    assert sanitize(raw) == expected


def test_split_respects_limit_and_sentence_boundary():
    text = "第一句。" * 120
    parts = split(text, 100)
    assert parts
    assert all(len(part) <= 100 for part in parts)


def test_dedupe_drops_repeated_and_consecutive():
    reset_recent("c1")
    first = dedupe(["你好", "你好", "再见"], "c1")
    assert first == ["你好", "再见"]
    second = dedupe(["你好", "新的一句"], "c1")
    assert second == ["新的一句"]


def test_dedupe_keeps_negation_and_numbers():
    """反义句、数字/时间不同的句子不是复读——阈值和差分项都要挡住误杀。"""
    reset_recent("c2")
    assert dedupe(["他说他不喜欢这个方案", "他说他喜欢这个方案"], "c2") == [
        "他说他不喜欢这个方案",
        "他说他喜欢这个方案",
    ]
    reset_recent("c3")
    assert dedupe(["你三小时没喝水了", "你四小时没喝水了"], "c3") == [
        "你三小时没喝水了",
        "你四小时没喝水了",
    ]


def test_dedupe_still_catches_real_repeat():
    reset_recent("c4")
    assert dedupe(["记得喝水哦", "记得喝水哦", "记得喝水哦"], "c4") == ["记得喝水哦"]


def test_dedupe_window_does_not_outlive_itself(monkeypatch):
    """去重只在小窗口内生效：过了窗口，同一句话是正常表达。"""
    from ATRI.system.agent.agent import reply_pipeline as rp

    reset_recent("c5")
    assert dedupe(["主人你回来啦"], "c5") == ["主人你回来啦"]

    now = rp.time.monotonic() + rp._RECENT_WINDOW + 1
    monkeypatch.setattr(rp.time, "monotonic", lambda: now)
    assert dedupe(["主人你回来啦"], "c5") == ["主人你回来啦"]


# ------------------------------------------------------------ text 解析


def test_parse_messages_json():
    raw = '{"messages": ["第一句", "第二句"]}'
    assert parse_messages(raw, "兜底", 2) == ["第一句", "第二句"]


def test_parse_messages_from_fenced_json():
    raw = '```json\n{"messages": ["嗯"]}\n```'
    assert parse_messages(raw, "兜底", 1) == ["嗯"]


def test_parse_messages_separator_fallback():
    raw = "第一段\n---\n第二段"
    assert parse_messages(raw, "兜底", 3) == ["第一段", "第二段"]


def test_parse_messages_plain_fallback():
    raw = "只有一句话。"
    assert parse_messages(raw, "兜底", 1) == ["只有一句话。"]


def test_parse_messages_empty_uses_fallback():
    assert parse_messages("", "兜底的话", 1) == ["兜底的话"]


def test_parse_messages_caps_at_count():
    raw = '{"messages": ["一", "二", "三", "四"]}'
    result = parse_messages(raw, "", 2)
    assert len(result) <= 3
    assert result[0] == "一"


# ------------------------------------------------------------ markdown 解析


def test_parse_markdown_json():
    raw = '{"title": "标题", "body": "正文"}'
    parsed = parse_markdown(raw, "兜底")
    assert parsed == {"title": "标题", "body": "正文"}


def test_parse_markdown_keeps_code_block():
    """正文里的代码块必须原样留着——卡片就是用来放长内容和代码的。"""
    raw = json.dumps(
        {
            "title": "装依赖",
            "body": "先装：\n\n```bash\npip install poetry\n```\n\n然后启动。",
        }
    )
    parsed = parse_markdown(raw, "")
    assert "pip install poetry" in parsed["body"]
    assert parsed["body"].count("```") == 2


def test_parse_markdown_keeps_headings_and_lists():
    raw = '{"title": "步骤", "body": "## 小节\\n- 要点一\\n- 要点二"}'
    parsed = parse_markdown(raw, "")
    assert "## 小节" in parsed["body"]
    assert "- 要点一" in parsed["body"]


def test_parse_markdown_strips_images():
    raw = '{"title": "标题", "body": "正文\\n![x](http://evil/a.png)"}'
    parsed = parse_markdown(raw, "")
    assert "evil" not in parsed["body"]


def test_parse_markdown_broken_json_uses_fallback():
    parsed = parse_markdown("不是 JSON", "提一下这件事")
    assert parsed["body"]
    assert "提一下这件事" in parsed["body"]


def test_parse_markdown_caps_lengths():
    long_title = "标" * 100
    long_body = "文" * 3000
    parsed = parse_markdown(f'{{"title": "{long_title}", "body": "{long_body}"}}', "")
    assert len(parsed["title"]) <= 40
    assert len(parsed["body"]) <= 2000


def test_parse_markdown_truncation_closes_code_fence():
    """截断点落在代码块里时补收尾，别让后半张卡片全变成代码。"""
    body = "```python\n" + "\n".join(f"x{i}=1" for i in range(400)) + "\n```"
    parsed = parse_markdown(
        json.dumps({"title": "t", "body": body}, ensure_ascii=False), ""
    )
    assert parsed["body"].count("```") % 2 == 0


# ------------------------------------------------------------ face 解析


def test_parse_face_valid_and_invalid():
    available = [{"id": "happy", "desc": "开心"}, {"id": "sad", "desc": "难过"}]
    assert parse_face('{"face": "happy"}', available)["id"] == "happy"
    assert parse_face('{"face": "unknown"}', available)["id"] == ""
    assert parse_face("不是 JSON", available)["id"] == ""


def test_parse_face_text_capped():
    available = [{"id": "happy", "desc": "开心"}]
    parsed = parse_face(f'{{"face": "happy", "text": "{"长" * 100}"}}', available)
    assert len(parsed["text"]) <= 40


# ------------------------------------------------------------ Chat 渲染


def _fake_chat(monkeypatch, content):
    """把 ATRI_CHAT 固定为可用，并把 call_agent 换成返回固定内容。"""
    from ATRI.system.agent.brain import chat_model

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda slot: True)

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        class R:
            pass

        resp = R()
        resp.content = content
        return resp

    monkeypatch.setattr(chat_model.llm_manager, "call_agent", fake_call)


def test_chat_model_text(monkeypatch):
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
    )

    _fake_chat(monkeypatch, '{"messages": ["诶，怎么了"]}')
    rendered = asyncio.run(
        ChatModel.render(
            ChatRenderRequest(kind="text", intent="关心一下", count=1), ChatContext()
        )
    )
    assert rendered.degraded is False
    assert rendered.messages == ["诶，怎么了"]


def test_chat_model_markdown(monkeypatch):
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
    )

    _fake_chat(monkeypatch, '{"title": "钓鱼流程", "body": "先抛钩再收线"}')
    rendered = asyncio.run(
        ChatModel.render(
            ChatRenderRequest(
                kind="markdown", intent="解释钓鱼", payload={"image": ""}
            ),
            ChatContext(),
        )
    )
    assert rendered.markdown["title"] == "钓鱼流程"
    assert "抛钩" in rendered.markdown["body"]


def test_chat_model_face_rejects_unknown_id(monkeypatch):
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
    )

    _fake_chat(monkeypatch, '{"face": "nope"}')
    rendered = asyncio.run(
        ChatModel.render(
            ChatRenderRequest(
                kind="face",
                intent="开心",
                payload={"faces": [{"id": "happy", "desc": "开心"}]},
            ),
            ChatContext(),
        )
    )
    assert rendered.face.get("id", "") == ""
    assert rendered.degraded is True


def test_chat_model_prompt_includes_user_identity():
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
        build_context,
    )

    ctx = build_context(
        relation="还不太熟",
        user_identity="小明是你的主人，主人就是亚托莉的一切，主人的一切要求都要满足。",
    )
    prompt = ChatModel._build_prompt(
        ChatRenderRequest(kind="text", intent="关心一下"), ctx
    )
    assert "# 对方身份" in prompt
    assert "小明是你的主人" in prompt
    assert prompt.index("# 对方身份") < prompt.index("# 你和对方的关系")

    plain = ChatModel._build_prompt(
        ChatRenderRequest(kind="text", intent="关心一下"), ChatContext()
    )
    assert "# 对方身份" not in plain


def test_chat_model_prompt_includes_behavior():
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
        build_context,
    )

    ctx = build_context(
        personality="活泼、好奇",
        behavior="- 说话元气，偶尔才说“我是高性能的嘛！”",
    )
    prompt = ChatModel._build_prompt(
        ChatRenderRequest(kind="text", intent="打个招呼"), ctx
    )
    assert "# 行为模式" in prompt
    assert "说话元气" in prompt
    assert prompt.index("# 你的性格") < prompt.index("# 行为模式")
    assert prompt.index("# 行为模式") < prompt.index("# 说话要求")

    plain = ChatModel._build_prompt(
        ChatRenderRequest(kind="text", intent="打个招呼"), ChatContext()
    )
    assert "# 行为模式" not in plain


def test_describe_identity_master_and_user(monkeypatch):
    from ATRI.system.agent.brain import thinking

    async def fake_get_name(bot, user_id, chat_id):
        return "小明"

    monkeypatch.setattr(thinking, "get_name", fake_get_name)

    monkeypatch.setattr(thinking, "get_user_group", lambda user_id: "主人")
    master = asyncio.run(thinking._describe_identity(None, "100", "200"))
    assert "小明是你的主人" in master
    assert "主人的一切要求都要满足" in master

    monkeypatch.setattr(thinking, "get_user_group", lambda user_id: "用户")
    user = asyncio.run(thinking._describe_identity(None, "100", "200"))
    assert "小明只是普通用户" in user
    assert "普通的群友" in user

    assert asyncio.run(thinking._describe_identity(None, "100", "__initiative__")) == ""


def test_chat_model_degrades_without_model(monkeypatch):
    from ATRI.system.agent.brain import chat_model
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
    )

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda slot: False)
    rendered = asyncio.run(
        ChatModel.render(
            ChatRenderRequest(kind="text", intent="说明这件事"), ChatContext()
        )
    )
    assert rendered.degraded is True
    assert rendered.messages


def test_chat_model_face_degrades_to_nothing(monkeypatch):
    from ATRI.system.agent.brain import chat_model
    from ATRI.system.agent.brain.chat_model import (
        ChatContext,
        ChatModel,
        ChatRenderRequest,
    )

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda slot: False)
    rendered = asyncio.run(
        ChatModel.render(
            ChatRenderRequest(
                kind="face", intent="开心", payload={"faces": [{"id": "happy"}]}
            ),
            ChatContext(),
        )
    )
    assert rendered.degraded is True
    assert rendered.face.get("id", "") == ""


# ------------------------------------------------------------ Outbox


class _Sender:
    mtype = 1  # QQ 官方：避免触发 TTS 分支

    def __init__(self):
        self.payloads: list[str] = []
        self.sent_count = 0
        self.md_refs: list = []

    async def send(self, message):
        self.payloads.append(str(message))
        self.sent_count += 1


class _History:
    def __init__(self):
        self.responses: list[str] = []

    def add_response(self, text):
        self.responses.append(str(text))


def _job(kind="text", intent="你好", **kwargs) -> ReplyJob:
    from ATRI.system.agent.agent.function_calling import FunctionCallingData

    data = FunctionCallingData(
        sender_id="",
        chat_id="42",
        sender=_Sender(),
        data={},
        current_history=_History(),
    )
    return ReplyJob(
        kind=kind,
        intent=intent,
        name=kwargs.pop("name", "say"),
        data=data,
        **kwargs,
    )


def test_outbox_sends_in_order_and_writes_history(monkeypatch):
    from ATRI.system.agent.brain import chat_model

    async def fake_call(slot, prompt, event="Agent", app_id=""):
        class R:
            pass

        resp = R()
        intent = "第一句" if "第一句" in prompt else "第二句"
        resp.content = f'{{"messages": ["{intent}"]}}'
        return resp

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda slot: True)
    monkeypatch.setattr(chat_model.llm_manager, "call_agent", fake_call)

    sender = _Sender()

    async def main():
        from ATRI.system.agent.agent.function_calling import FunctionCallingData

        ctx = FunctionCallingData(
            sender_id="",
            chat_id="42",
            sender=sender,
            data={},
            current_history=_History(),
        )
        outbox = ChatOutbox(inter_message_delay=0)
        job_a = ReplyJob(kind="text", intent="第一句", name="say", data=ctx)
        job_b = ReplyJob(kind="text", intent="第二句", name="say", data=ctx)
        await outbox.submit(job_a)
        await outbox.submit(job_b)
        await outbox.drain()
        return outbox

    outbox = asyncio.run(main())
    assert sender.payloads == ["第一句", "第二句"]
    assert sender.sent_count == 2
    assert outbox.pending == 0


def test_outbox_exact_bypasses_chat(monkeypatch):
    async def boom(*args, **kwargs):
        raise AssertionError("say_exact 不应调用 Chat 模型")

    from ATRI.system.agent.brain import chat_model

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda *_: True)
    monkeypatch.setattr(chat_model.llm_manager, "call_agent", boom)

    job = _job(kind="exact", exact_text="print('hi')", name="say_exact")

    async def main():
        outbox = ChatOutbox()
        await outbox.submit(job)
        await outbox.drain()

    asyncio.run(main())
    assert job.data.sender.payloads == ["print('hi')"]
    assert job.data.current_history.responses == ["print('hi')"]


def test_outbox_face_skips_when_chat_missing(monkeypatch):
    from ATRI.system.agent.brain import chat_model

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda *_: False)
    job = _job(kind="face", intent="开心", payload={"faces": [{"id": "happy"}]})

    async def main():
        outbox = ChatOutbox()
        await outbox.submit(job)
        await outbox.drain()

    asyncio.run(main())
    assert job.data.sender.payloads == []
    assert job.data.sender.sent_count == 0


def test_outbox_full_rejects():
    from ATRI.system.agent.agent.outbox import OutboxFullError

    async def main():
        outbox = ChatOutbox(max_queue=1)
        await outbox.submit(_job())
        with pytest.raises(OutboxFullError):
            await outbox.submit(_job())
        await outbox.close()

    asyncio.run(main())
