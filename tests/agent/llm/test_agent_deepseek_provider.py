"""DeepSeek 供应商：推理模型不收 temperature、思考内容兜底、两种 usage 形状。"""

from ATRI.system.agent.llm.deepseek import DEFAULT_ENDPOINT, DeepSeekModel


def _model(model_id: str, **kwargs) -> DeepSeekModel:
    return DeepSeekModel(
        name=f"ds/{model_id}",
        model=model_id,
        endpoint=DEFAULT_ENDPOINT,
        api_key="k",
        temperature=0.7,
        **kwargs,
    )


def test_registered_as_provider_type():
    from ATRI.system.agent.llm import provider_type

    assert "deepseek" in provider_type


def test_chat_model_keeps_temperature():
    payload = _model("deepseek-chat")._build_payload([], None)

    assert payload["temperature"] == 0.7


def test_reasoner_drops_temperature():
    """推理模型带 temperature 会被官方接口直接 400。"""
    payload = _model("deepseek-reasoner")._build_payload([], None)

    assert "temperature" not in payload


def test_data_supplied_temperature_wins():
    payload = _model("deepseek-reasoner", data={"temperature": 0.2})._build_payload(
        [], None
    )

    assert payload["temperature"] == 0.2


def test_stream_requests_usage():
    """流式默认不回 usage，不带 stream_options 就拿不到缓存命中数。"""
    payload = _model("deepseek-chat", stream=True)._build_payload([], None)

    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}


def test_cache_key_lands_in_user_id():
    """DeepSeek 用 user_id 做缓存隔离。"""
    payload = _model("deepseek-chat", cache_field="user_id")._build_payload(
        [], "atri-dev12345-think"
    )

    assert payload["user_id"] == "atri-dev12345-think"


def test_no_cache_key_sends_nothing():
    payload = _model("deepseek-chat", cache_field="user_id")._build_payload([], None)

    assert "user_id" not in payload


def test_provider_locked_field_is_not_overridable():
    """供应商定死字段时，模型上的自定义值不会生效。"""
    from ATRI.system.agent.llm import get_spec, provider_type

    spec = get_spec("deepseek")
    model = provider_type["deepseek"](
        name="ds/x",
        model="deepseek-chat",
        endpoint="",
        api_key="k",
        temperature=0.7,
        cache_field=spec.cache_field,
        cache_field_locked=bool(spec.cache_field),
    )

    assert model.cache_field == "user_id"
    assert model.cache_field_locked is True


def test_provider_spec_declares_user_id_field():
    from ATRI.system.agent.llm import get_spec

    assert get_spec("deepseek").cache_field == "user_id"


def test_usage_reads_native_cache_field():
    usage = DeepSeekModel._usage_from_dict(
        {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 80}
    )

    assert usage.cache_hit_tokens == 80


def test_usage_reads_openai_shape_too():
    """同一个 provider 也可能换成兼容网关，两种形状都要认。"""
    usage = DeepSeekModel._usage_from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 80},
        }
    )

    assert usage.cache_hit_tokens == 80


def test_empty_content_falls_back_to_reasoning():
    assert (
        DeepSeekModel._message_text({"content": "", "reasoning_content": "想一想"})
        == "想一想"
    )
    assert (
        DeepSeekModel._message_text({"content": "正文", "reasoning_content": "想一想"})
        == "正文"
    )


def test_parse_response_shape():
    resp = _model("deepseek-chat")._parse_response(
        {
            "choices": [{"message": {"content": "pong"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        }
    )

    assert resp.content == "pong"
    assert resp.usage.prompt_tokens == 5
    assert resp.finish_reason == "length"


def test_factory_fills_default_endpoint():
    from ATRI.system.agent.llm import create_deepseek_model

    model = create_deepseek_model(
        name="ds/x",
        model="deepseek-chat",
        endpoint="",
        api_key="k",
        temperature=0.7,
    )

    assert model.endpoint == DEFAULT_ENDPOINT
