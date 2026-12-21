"""模型调用：缓存标识、流式、系统提示词。

三件事都只在模型设置里手动开启，默认关；关掉时请求体与旧版逐字节一致。
"""

import json

import pytest

from ATRI.system.agent.llm.model import (
    DEVICE_ID_MAX,
    LLMModel,
    _parse_stream,
    cache_identity,
)


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


class FakePost:
    """记录最后一次请求体，并返回固定响应。"""

    def __init__(self, text='{"choices":[{"message":{"content":"pong"}}]}'):
        self.payload = None
        self.text = text

    async def __call__(self, url, json=None, headers=None):
        self.payload = json
        return FakeResponse(self.text)


def _model(**kwargs):
    return LLMModel(
        name="probe/model",
        model="probe-id",
        endpoint="https://example.com/v1",
        api_key="sk-test",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_defaults_do_not_change_request(monkeypatch):
    """默认关：请求体里不该多出任何新字段。"""
    from ATRI.system.agent.llm import model as model_mod

    post = FakePost()
    monkeypatch.setattr(model_mod.request, "post", post)

    await _model().call("hi", cache_key="atri-dev12345-think")

    assert set(post.payload) == {"model", "messages", "temperature"}


@pytest.mark.asyncio
async def test_cache_field_user(monkeypatch):
    from ATRI.system.agent.llm import model as model_mod

    post = FakePost()
    monkeypatch.setattr(model_mod.request, "post", post)

    await _model(cache_field="user").call("hi", cache_key="atri-dev-123")

    assert post.payload["user"] == "atri-dev-123"


@pytest.mark.asyncio
async def test_cache_field_prompt_cache_key(monkeypatch):
    from ATRI.system.agent.llm import model as model_mod

    post = FakePost()
    monkeypatch.setattr(model_mod.request, "post", post)

    await _model(cache_field="prompt_cache_key").call("hi", cache_key="atri-dev-123")

    assert post.payload["prompt_cache_key"] == "atri-dev-123"
    assert "user" not in post.payload


@pytest.mark.asyncio
async def test_cache_field_without_identity_sends_nothing(monkeypatch):
    """没有对话人也没有会话时，不发空标识。"""
    from ATRI.system.agent.llm import model as model_mod

    post = FakePost()
    monkeypatch.setattr(model_mod.request, "post", post)

    await _model(cache_field="user").call("hi")

    assert "user" not in post.payload


@pytest.mark.asyncio
async def test_data_supplied_field_wins(monkeypatch):
    """附加配置里显式写死的值优先，不被自动标识覆盖。"""
    from ATRI.system.agent.llm import model as model_mod

    post = FakePost()
    monkeypatch.setattr(model_mod.request, "post", post)

    await _model(cache_field="user", data={"user": "fixed"}).call(
        "hi", cache_key="atri-dev-123"
    )

    assert post.payload["user"] == "fixed"


@pytest.mark.asyncio
async def test_stream_flag_and_parsing(monkeypatch):
    """stream=true 时请求带 stream，且把分块拼回完整文本。"""
    from ATRI.system.agent.llm import model as model_mod

    chunks = [
        {"choices": [{"delta": {"content": "你"}}]},
        {"choices": [{"delta": {"content": "好"}}]},
        {
            "choices": [{"delta": {}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        },
    ]
    body = "\n\n".join(f"data: {json.dumps(c, ensure_ascii=False)}" for c in chunks)
    post = FakePost(text=body + "\n\ndata: [DONE]\n")
    monkeypatch.setattr(model_mod.request, "post", post)

    resp = await _model(stream=True).call("hi")

    assert post.payload["stream"] is True
    assert resp.content == "你好"
    assert resp.usage.prompt_tokens == 5
    assert resp.usage.output_tokens == 2


def test_stream_without_payload_raises():
    from ATRI.system.agent.llm.model import ModelRequestError

    with pytest.raises(ModelRequestError):
        _parse_stream(FakeResponse("data: [DONE]\n"))


def test_stream_error_status_raises():
    from ATRI.system.agent.llm.model import ModelRequestError

    with pytest.raises(ModelRequestError):
        _parse_stream(FakeResponse("nope", status_code=500))


def test_stream_and_plain_response_read_finish_reason():
    chunks = [
        {"choices": [{"delta": {"content": "半"}}]},
        {
            "choices": [{"delta": {"content": "截"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        },
    ]
    body = "\n".join(f"data: {json.dumps(c, ensure_ascii=False)}" for c in chunks)
    stream_resp = _parse_stream(FakeResponse(body + "\n\ndata: [DONE]\n"))
    assert stream_resp.content == "半截"
    assert stream_resp.finish_reason == "length"

    plain = _model()._parse_response(
        {"choices": [{"message": {"content": "pong"}, "finish_reason": "length"}]}
    )
    assert plain.finish_reason == "length"


def test_cache_identity_is_prefixed_device_and_app():
    assert cache_identity("think", "dev12345") == "atri-dev12345-think"


def test_cache_identity_requires_both_parts():
    """没有 app_id 就不发缓存标识——宁可不缓存，也不落到别人的前缀上。"""
    assert cache_identity("", "dev12345") is None
    assert cache_identity("think", "") is None


def test_cache_identity_rejects_bad_input():
    assert cache_identity("think", "dev-12345") is None
    assert cache_identity("th ink", "dev12345") is None
    assert cache_identity("x" * 65, "dev12345") is None
    assert cache_identity("think", "d" * (DEVICE_ID_MAX + 1)) is None


def test_provider_model_defaults_are_off():
    from ATRI.system.agent.llm.provider import LLMModel as ConfigModel

    model = ConfigModel(name="m", model="m-id")

    assert model.cache_field == ""
    assert model.stream is False


def test_provider_model_rejects_unknown_cache_field():
    from ATRI.system.agent.llm.provider import LLMModel as ConfigModel

    assert ConfigModel(name="m", model="m-id", cache_field="whatever").cache_field == ""
    assert ConfigModel(name="m", model="m-id", cache_field="user").cache_field == "user"
    assert (
        ConfigModel(name="m", model="m-id", cache_field="user_id").cache_field
        == "user_id"
    )
    assert (
        ConfigModel(name="m", model="m-id", cache_field="prompt_cache_key").cache_field
        == "prompt_cache_key"
    )
