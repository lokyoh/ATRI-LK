"""内置 Edge 语音、朗读清洗、语音开关与通道判定。"""

import asyncio
from pathlib import Path

import pytest

# ------------------------------------------------------------ 朗读文本清洗


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("（笑）真的假的", "真的假的"),
        ("*点头* 唔", "唔"),
        ("看这里 [CQ:image,file=a.png] 好耶", "看这里 好耶"),
        ("[标题](https://a.b/c)", "标题"),
        ("打开 https://a.b/c 就行", "打开 就行"),
        ("**强调**的文本", "强调的文本"),
        ("😀好耶🎉", "好耶"),
        ("多行\n\n文本", "多行 文本"),
    ],
)
def test_prepare_speech_text_strips_unreadable_parts(raw, expected):
    from ATRI.system.agent.llm.speech import prepare_speech_text

    assert prepare_speech_text(raw) == expected


def test_prepare_speech_text_returns_empty_when_nothing_readable():
    from ATRI.system.agent.llm.speech import prepare_speech_text

    assert prepare_speech_text("😀🎉") == ""
    assert prepare_speech_text("") == ""


def test_prepare_speech_text_truncates_on_sentence_boundary():
    from ATRI.system.agent.llm.speech import prepare_speech_text

    text = "第一句。" + "第二句很长很长" * 20
    body = prepare_speech_text(text, 20)
    assert len(body) <= 20
    assert body.startswith("第一句")


# ------------------------------------------------------------ 语速开关与字数


def test_speech_limit_defaults_and_override(monkeypatch):
    from ATRI.system.agent.llm import tts
    from ATRI.system.agent.llm.tts import DEFAULT_MAX_CHARS, _speech_limit

    monkeypatch.setattr(tts, "_read_config_value", lambda key: None)
    assert _speech_limit() == DEFAULT_MAX_CHARS

    monkeypatch.setattr(tts, "_read_config_value", lambda key: 0)
    assert _speech_limit() == 0

    assert _speech_limit(25) == 25


def test_generate_audio_skips_without_model(monkeypatch):
    from ATRI.system.agent.llm import tts

    monkeypatch.setattr(
        "ATRI.system.agent.llm.llm_manager.has_slot", lambda slot: False
    )
    assert asyncio.run(tts.generate_audio("你好")) is None


def test_generate_audio_sends_cleaned_text(monkeypatch):
    from ATRI.system.agent.llm import tts

    captured = {}

    class Resp:
        content = Path("audio.mp3")

    class FakeManager:
        def has_slot(self, slot):
            return True

        async def call_agent(self, slot, content, event="Agent", app_id=""):
            captured["content"] = content
            return Resp()

    monkeypatch.setattr("ATRI.system.agent.llm.llm_manager", FakeManager())
    assert asyncio.run(tts.generate_audio("（笑）你好呀 [CQ:face,id=1]")) == Path(
        "audio.mp3"
    )
    assert captured["content"] == "你好呀"


def test_generate_audio_over_limit_skips(monkeypatch):
    from ATRI.system.agent.llm import tts

    class FakeManager:
        def has_slot(self, slot):
            return True

        async def call_agent(self, slot, content, event="Agent", app_id=""):
            raise AssertionError("超过字数上限不应调用语音模型")

    monkeypatch.setattr("ATRI.system.agent.llm.llm_manager", FakeManager())
    assert asyncio.run(tts.generate_audio("很长的一句话", max_chars=2)) is None


# ------------------------------------------------------------ 内置供应商


def test_edge_provider_is_registered():
    from ATRI.system.agent.llm import PROVIDERS, get_spec, provider_type

    spec = get_spec("edge-tts")
    assert spec is not None
    assert spec.label == "Edge TTS（内置）"
    assert spec.probe_cleanup is True
    assert "edge-tts" in PROVIDERS
    assert provider_type["edge-tts"] is spec.factory


def test_ensure_default_provider_only_when_no_tts_model(monkeypatch):
    from ATRI.system.agent.llm import edge_voice
    from ATRI.system.agent.llm.provider import ProviderManager

    monkeypatch.setattr(ProviderManager, "providers", {})
    assert edge_voice.ensure_default_provider() is True
    provider = ProviderManager.providers[edge_voice.PROVIDER_NAME]
    assert provider.provider_type == edge_voice.PROVIDER_KEY
    assert [model.type for model in provider.models] == ["tts"]

    # 再补一次不会重复，也不会覆盖
    assert edge_voice.ensure_default_provider() is False


def test_ensure_default_provider_keeps_user_tts_model(monkeypatch):
    from ATRI.system.agent.llm import edge_voice
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager

    provider = LLMProvider(
        provider_name="user-tts",
        provider_type="tts",
        url="https://example.invalid/v1",
        models=[LLMModel(name="user-tts/model", model="tts-1", type=["tts"])],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )
    assert edge_voice.ensure_default_provider() is False
    assert edge_voice.PROVIDER_NAME not in ProviderManager.providers


def test_edge_model_carries_synthesis_params():
    from ATRI.system.agent.llm import edge_voice

    model = edge_voice.create_edge_tts_model(
        name="edge-tts/晓伊",
        model="",
        endpoint="",
        api_key="",
        temperature=0.7,
        data={"rate": "+0%"},
    )
    assert model.model == edge_voice.DEFAULT_VOICE
    assert model.data["voice"] == edge_voice.DEFAULT_VOICE
    assert model.data["rate"] == "+0%"
    assert model.data["pitch"] == edge_voice.DEFAULT_DATA["pitch"]
    assert model.call_func is edge_voice.call_func


def test_edge_call_func_reports_empty_audio(monkeypatch):
    """合成不出音频时报错，而不是把空文件发出去。"""
    import sys

    from ATRI.system.agent.llm import edge_voice
    from ATRI.system.agent.llm.model import ModelRequestError

    class FakeTTS:
        def __init__(self, **kwargs):
            pass

        async def save(self, path):
            Path(path).write_bytes(b"")

    class FakeEdge:
        Communicate = FakeTTS

    model = edge_voice.create_edge_tts_model(
        name="m", model="", endpoint="", api_key="", temperature=0.7
    )
    monkeypatch.setattr(edge_voice, "AGENT_TEMP_DIR", Path())
    monkeypatch.setitem(sys.modules, "edge_tts", FakeEdge)

    with pytest.raises(ModelRequestError):
        asyncio.run(edge_voice.call_func(model, "你好"))


def test_edge_call_func_writes_audio(monkeypatch, tmp_path):
    """成功时返回 mp3 路径。"""
    import sys

    from ATRI.system.agent.llm import edge_voice

    class FakeTTS:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def save(self, path):
            Path(path).write_bytes(b"ID3fake")

    class FakeEdge:
        Communicate = FakeTTS

    model = edge_voice.create_edge_tts_model(
        name="m", model="", endpoint="", api_key="", temperature=0.7
    )
    monkeypatch.setattr(edge_voice, "AGENT_TEMP_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "edge_tts", FakeEdge)

    resp = asyncio.run(edge_voice.call_func(model, "你好"))
    assert Path(resp.content).exists()
    assert Path(resp.content).suffix == ".mp3"


# ------------------------------------------------------------ 7.x 参数校验


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("zh-CN-XiaoyiNeural", "zh-CN-XiaoyiNeural"),
        ("zh-CN-Xiaoyi", "zh-CN-XiaoyiNeural"),
        (
            "Microsoft Server Speech Text to Speech Voice (zh-CN, XiaoyiNeural)",
            "Microsoft Server Speech Text to Speech Voice (zh-CN, XiaoyiNeural)",
        ),
        ("", "zh-CN-XiaoyiNeural"),
        ("不是音色", "zh-CN-XiaoyiNeural"),
    ],
)
def test_normalize_voice(raw, expected):
    """7.x 会严格校验音色；漏 Neural 的补上，乱写的回默认。"""
    from ATRI.system.agent.llm import edge_voice

    assert edge_voice.normalize_voice(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("-10%", "-10%"),
        ("-10", "-10%"),
        ("10%", "+10%"),
        ("0%", "+0%"),
        ("+0.5%", "+0%"),
        ("－10%", "-10%"),
    ],
)
def test_normalize_percent(raw, expected):
    from ATRI.system.agent.llm import edge_voice

    assert edge_voice.normalize_percent(raw, "-10%") == expected


@pytest.mark.parametrize(
    "raw,expected",
    [("+30Hz", "+30Hz"), ("30", "+30Hz"), ("+30", "+30Hz"), ("-10Hz", "-10Hz")],
)
def test_normalize_hz(raw, expected):
    from ATRI.system.agent.llm import edge_voice

    assert edge_voice.normalize_hz(raw, "+30Hz") == expected


def test_invalid_speed_falls_back_to_default():
    """写坏的值不该让整条语音失败，退回默认并只告警一次。"""
    from ATRI.system.agent.llm import edge_voice

    assert edge_voice.normalize_percent("abc", "-10%") == "-10%"
    assert edge_voice.normalize_hz("快一点", "+30Hz") == "+30Hz"


def test_edge_call_func_feeds_normalized_params(monkeypatch, tmp_path):
    """交给 edge-tts 的必须是 7.x 认的写法，否则库直接 ValueError。"""
    import sys

    from ATRI.system.agent.llm import edge_voice

    captured = {}

    class FakeTTS:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def save(self, path):
            Path(path).write_bytes(b"ID3")

    class FakeEdge:
        Communicate = FakeTTS

    model = edge_voice.create_edge_tts_model(
        name="m",
        model="",
        endpoint="",
        api_key="",
        temperature=0.7,
        data={"voice": "zh-CN-Xiaoyi", "rate": "-10", "pitch": "30", "volume": "0%"},
    )
    monkeypatch.setattr(edge_voice, "AGENT_TEMP_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "edge_tts", FakeEdge)

    asyncio.run(edge_voice.call_func(model, "你好"))
    assert captured["voice"] == "zh-CN-XiaoyiNeural"
    assert captured["rate"] == "-10%"
    assert captured["pitch"] == "+30Hz"
    assert captured["volume"] == "+0%"


def test_edge_communicate_accepts_our_defaults():
    """默认参数要能被真实的 edge-tts 接住（回归：7.x 起严格校验）。"""
    edge_tts = pytest.importorskip("edge_tts")
    from ATRI.system.agent.llm import edge_voice

    params = edge_voice._coerce_params(edge_voice.DEFAULT_DATA)
    tts = edge_voice._build_communicate(
        edge_tts, "你好", params, None, dict(edge_voice.DEFAULT_DATA)
    )
    assert tts.tts_config.rate == "-10%"
    assert tts.tts_config.pitch == "+30Hz"


# ------------------------------------------------------------ 403 与版本门槛


def test_outdated_version_is_rejected_before_request(monkeypatch):
    """6.x 连微软语音服务只会 403；提前拦住并说清怎么升。"""
    from ATRI.system.agent.llm import edge_voice

    monkeypatch.setattr(edge_voice, "_edge_version", lambda: "6.1.19")
    ok, hint = edge_voice.version_is_usable()
    assert ok is False
    assert "6.1.19" in hint
    assert edge_voice.MIN_EDGE_VERSION in hint


def test_new_version_passes_the_gate(monkeypatch):
    from ATRI.system.agent.llm import edge_voice

    monkeypatch.setattr(edge_voice, "_edge_version", lambda: "7.3.1")
    assert edge_voice.version_is_usable() == (True, "")
    monkeypatch.setattr(edge_voice, "_edge_version", lambda: "7.4.0")
    assert edge_voice.version_is_usable() == (True, "")


def test_unknown_version_is_not_blocked(monkeypatch):
    """读不出版本时不拦——宁可让它真连一次，也不要误伤。"""
    from ATRI.system.agent.llm import edge_voice

    monkeypatch.setattr(edge_voice, "_edge_version", lambda: "")
    assert edge_voice.version_is_usable() == (True, "")


def test_403_is_translated_into_actionable_hint():
    """403 最常见，错误信息要能直接指导排查，而不是丢原始 url。"""
    from ATRI.system.agent.llm import edge_voice

    exc = Exception("403, message='Invalid response status', url='wss://...'")
    explained = edge_voice._explain(exc)
    text = str(explained)
    assert "403" in text
    assert "版本" in text
    assert "proxy" in text or "时间" in text


def test_non_403_errors_pass_through():
    from ATRI.system.agent.llm import edge_voice

    exc = ValueError("其他错误")
    assert edge_voice._explain(exc) is exc


# ------------------------------------------------------------ 发送通道


def test_default_sender_cannot_send_record():
    from ATRI.system.agent.agent.sender import ChatSender, OneBotChatSender

    class _Matcher:
        pass

    assert ChatSender().can_send_record() is False
    assert OneBotChatSender.__new__(OneBotChatSender).can_send_record() is True


def test_qq_sender_can_send_record():
    """QQ 官方群聊/C2C 也能发语音：走 file_audio，由适配器上传成文件。"""
    from ATRI.system.agent.agent.sender import QQChatSender

    sender = QQChatSender.__new__(QQChatSender)
    assert sender.can_send_record() is True


def test_qq_record_message_is_file_audio(tmp_path):
    from ATRI.message import QQMessage

    audio = tmp_path / "voice.mp3"
    audio.write_bytes(b"ID3fake")

    seg = QQMessage.rec_msg(audio)
    assert seg.type == "file_audio"
    assert seg.data["content"] == b"ID3fake"
    assert seg.data["file_name"] == "voice.mp3"


def test_onebot_record_message_is_record():
    from ATRI.message import rec_msg

    assert rec_msg(b"x").type == "record"


# ------------------------------------------------------------ 参数映射


def _prepared(name: str, args: dict):
    from ATRI.system.agent.agent import action_executor as mod
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        register_function_calling,
    )

    register_function_calling()
    data = FunctionCallingData(
        sender_id="",
        chat_id="42",
        sender=_VoiceSender(),
        data=args,
        current_history=None,
    )
    return mod._Prepared(
        index=0,
        raw_name=name,
        name=name,
        func=None,
        data=data,
        action="",
        returns_data=False,
        parallel_safe=False,
        target="",
    )


@pytest.mark.parametrize("name", ["say", "md"])
def test_voice_argument_reaches_reply_job(name):
    """模型给的 voice=true 必须一路带到 ReplyJob，否则等于白填。"""
    from ATRI.system.agent.agent.action_executor import ActionExecutor

    job = ActionExecutor._build_job(
        _prepared(name, {"intent": "晚安", "voice": "true"})
    )
    assert job.voice is True


def test_voice_defaults_off_in_reply_job():
    from ATRI.system.agent.agent.action_executor import ActionExecutor

    assert (
        ActionExecutor._build_job(_prepared("say", {"intent": "在的"})).voice is False
    )


# ------------------------------------------------------------ 配置项


def test_voice_settings_default_allow_model_choice():
    from ATRI.configs import plugin_config
    from ATRI.system.agent.config import AgentConfig

    service = "__voice_probe__"
    cfg = AgentConfig(service, auto_save=False)
    try:
        assert cfg.get("tts_enabled") is True
        assert cfg.get("tts_max_chars") == 60
    finally:
        plugin_config.pop(service, None)


# ------------------------------------------------------------ Outbox 语音


class _VoiceSender:
    mtype = 0

    def __init__(self):
        self.payloads: list[str] = []
        self.records: list[str] = []
        self.sent_count = 0
        self.md_refs: list = []

    def can_send_record(self) -> bool:
        return True

    async def send(self, message):
        self.payloads.append(str(message))
        self.sent_count += 1

    async def send_record(self, path):
        self.records.append(str(path))
        return True


class _NoVoiceSender(_VoiceSender):
    def can_send_record(self) -> bool:
        return False


def _voice_outbox(sender, monkeypatch, audio: Path):
    from ATRI.system.agent.agent.function_calling import FunctionCallingData
    from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob

    class _History:
        def __init__(self):
            self.responses = []

        def add_response(self, text):
            self.responses.append(str(text))

    async def fake_generate(text, app_id="tts", max_chars=None):
        return audio

    monkeypatch.setattr("ATRI.system.agent.llm.tts.generate_audio", fake_generate)

    data = FunctionCallingData(
        sender_id="",
        chat_id="42",
        sender=sender,
        data={},
        current_history=_History(),
    )
    return ChatOutbox(inter_message_delay=0), data, ReplyJob


def test_voice_argument_sends_extra_audio(tmp_path, monkeypatch):
    """模型要求 voice=true 时，文字之后补一条语音。"""
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    sender = _VoiceSender()
    outbox, data, job_cls = _voice_outbox(sender, monkeypatch, audio)

    async def main():
        await outbox.submit(
            job_cls(kind="exact", exact_text="晚安啦", voice=True, data=data)
        )
        await outbox.drain()

    asyncio.run(main())
    assert sender.payloads == ["晚安啦"]
    assert sender.records == [str(audio)]


def test_without_voice_argument_only_text(tmp_path, monkeypatch):
    """默认不发语音：模型没说 voice 就不要附音频。"""
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    sender = _VoiceSender()
    outbox, data, job_cls = _voice_outbox(sender, monkeypatch, audio)

    async def main():
        await outbox.submit(job_cls(kind="exact", exact_text="好", data=data))
        await outbox.drain()

    asyncio.run(main())
    assert sender.records == []


def test_tts_switch_off_blocks_voice(tmp_path, monkeypatch):
    """总开关关闭时，模型要求也不发语音。"""
    import importlib

    config_mod = importlib.import_module("ATRI.system.agent.config")
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    sender = _VoiceSender()
    outbox, data, job_cls = _voice_outbox(sender, monkeypatch, audio)
    monkeypatch.setattr(config_mod.config, "get", lambda key, default=None: False)

    async def main():
        await outbox.submit(
            job_cls(kind="exact", exact_text="晚安", voice=True, data=data)
        )
        await outbox.drain()

    asyncio.run(main())
    assert sender.payloads == ["晚安"]
    assert sender.records == []


def test_channel_without_record_support_skips_voice(tmp_path, monkeypatch):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    sender = _NoVoiceSender()
    outbox, data, job_cls = _voice_outbox(sender, monkeypatch, audio)

    async def main():
        await outbox.submit(
            job_cls(kind="exact", exact_text="晚安", voice=True, data=data)
        )
        await outbox.drain()

    asyncio.run(main())
    assert sender.records == []
