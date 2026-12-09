import pytest


def get_test_model_endpoint():
    from ATRI.system.webapi.api.tabs.agent import router

    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", None) == "/agent/test_model"
    )


@pytest.mark.asyncio
async def test_test_model_calls_configured_provider(monkeypatch):
    from ATRI.system.agent.llm import LLMResponse, provider_type
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager

    provider = LLMProvider(
        provider_name="test-provider",
        provider_type="openai",
        url="https://example.com/v1",
        api_key="test-key",
        models=[LLMModel(name="test-model", model="test-model-id")],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )
    captured = {}

    class TestModel:
        async def call(self, content):
            captured["content"] = content
            return LLMResponse(content="OK")

    def create_model(**kwargs):
        captured.update(kwargs)
        return TestModel()

    monkeypatch.setitem(provider_type, "openai", create_model)

    result = await get_test_model_endpoint()(
        provider_name=provider.provider_name,
        model_name="test-model",
    )

    assert result.suc is True
    assert captured["api_key"] == "test-key"
    assert captured["model"] == "test-model-id"
    assert captured["content"] == "请仅回复 OK。"


@pytest.mark.asyncio
async def test_test_model_uses_supported_sys1_question_type(monkeypatch):
    from ATRI.system.agent.llm import LLMResponse, provider_type
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager

    provider = LLMProvider(
        provider_name="test-provider",
        provider_type="sys1",
        models=[LLMModel(name="test-model", model="test-model-id")],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )
    captured = {}

    class TestModel:
        async def call(self, content):
            captured.update(content.to_dict())
            return LLMResponse(content="OK")

    monkeypatch.setitem(provider_type, "sys1", lambda **kwargs: TestModel())

    result = await get_test_model_endpoint()(
        provider_name=provider.provider_name,
        model_name="test-model",
    )

    assert result.suc is True
    assert captured["questions"]["connectivity"]["type"] == "noul"


@pytest.mark.asyncio
async def test_test_model_reports_api_errors(monkeypatch):
    from ATRI.system.agent.llm import provider_type
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager

    provider = LLMProvider(
        provider_name="test-provider",
        provider_type="openai",
        models=[LLMModel(name="test-model", model="test-model-id")],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )

    class TestModel:
        async def call(self, content):
            raise RuntimeError("connection failed")

    monkeypatch.setitem(provider_type, "openai", lambda **kwargs: TestModel())

    result = await get_test_model_endpoint()(
        provider_name=provider.provider_name,
        model_name="test-model",
    )

    assert result.suc is False
    assert "connection failed" in result.info
