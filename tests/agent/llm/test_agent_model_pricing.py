"""模型计费配置与费用换算接口。

覆盖：
1. `ModelPricing` 的单价校验与费用换算（缓存命中按 cache_hit 单价，且截断到输入范围内）；
2. `LLMModel` 的 `pricing` 字段可省略、可从 dict 载入，并经 provider.yml 往返；
3. `/agent/get_model_pricing` 只返回配置了计费的模型，并按模型 name 汇总；
4. 路由声明的 response_model 不会丢掉计费字段。
"""

import json

import pytest


def test_pricing_calculate_cost_caches_are_priced_separately():
    from ATRI.system.agent.llm.provider import ModelPricing

    pricing = ModelPricing(input=2.0, output=8.0, cache_hit=0.5)
    # 100 万输入，其中 40 万命中缓存 -> 60 万按输入价、40 万按缓存价；50 万输出
    cost = pricing.calculate_cost(
        prompt_tokens=1_000_000,
        output_tokens=500_000,
        cache_hit_tokens=400_000,
    )
    assert cost == pytest.approx(0.6 * 2.0 + 0.4 * 0.5 + 0.5 * 8.0)


def test_pricing_clamps_cache_hit_to_prompt_tokens():
    from ATRI.system.agent.llm.provider import ModelPricing

    pricing = ModelPricing(input=1.0, output=1.0, cache_hit=0.0)
    # 异常的缓存命中大于输入时按输入截断，费用不会为负
    assert pricing.calculate_cost(100, 0, 500) == pytest.approx(0.0)
    assert pricing.calculate_cost(0, 0, 0) == 0.0


def test_pricing_rejects_negative_and_nan():
    from ATRI.system.agent.llm.provider import ModelPricing

    for bad in (-1, float("nan"), "abc"):
        with pytest.raises(ValueError):
            ModelPricing(input=bad)


def test_llmmodel_pricing_is_optional_and_roundtrips():
    from ATRI.system.agent.llm.provider import LLMModel

    plain = LLMModel(name="m", model="m-id", type="chat")
    assert plain.pricing is None

    model = LLMModel(
        name="m",
        model="m-id",
        type="chat",
        pricing={"input": 2, "output": 8, "cache_hit": 0.5},
    )
    assert model.pricing is not None
    assert model.pricing.input == 2.0

    dumped = model.model_dump()
    assert dumped["pricing"] == {"input": 2.0, "output": 8.0, "cache_hit": 0.5}
    assert LLMModel(**dumped).pricing == model.pricing


def test_provider_yaml_with_pricing_roundtrip(tmp_path):
    """计费配置经 provider.yml 的 yaml dump/load 后保持一致，且旧配置（无 pricing）仍可加载。"""
    import yaml

    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider

    provider = LLMProvider(
        provider_name="p",
        provider_type="openai",
        url="https://example.com/v1",
        models=[
            LLMModel(name="priced", model="x", type="chat", pricing={"input": 2.5}),
            LLMModel(name="legacy", model="y", type="tool"),
        ],
    )
    path = tmp_path / "provider.yml"
    path.write_text(
        yaml.dump(
            {provider.provider_name: provider.model_dump()},
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    reloaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    parsed = LLMProvider(**reloaded["p"])
    assert parsed.models[0].pricing is not None
    assert parsed.models[0].pricing.input == 2.5
    assert parsed.models[0].pricing.output == 0.0
    assert parsed.models[1].pricing is None


def get_pricing_endpoint():
    from ATRI.system.webapi.api.tabs.agent import router

    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", None) == "/agent/get_model_pricing"
    )


@pytest.mark.asyncio
async def test_get_model_pricing_returns_only_priced_models(monkeypatch):
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager

    provider = LLMProvider(
        provider_name="test-provider",
        provider_type="openai",
        url="https://example.com/v1",
        models=[
            LLMModel(
                name="priced",
                model="priced-id",
                pricing={"input": 1, "output": 2, "cache_hit": 0.1},
            ),
            LLMModel(name="free", model="free-id"),
        ],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )

    result = await get_pricing_endpoint()()

    assert result.suc is True
    assert result.data is not None
    assert list(result.data) == ["priced"]
    entry = result.data["priced"]
    assert entry.unit_tokens == 1_000_000
    assert entry.pricing.model_dump() == {"input": 1.0, "output": 2.0, "cache_hit": 0.1}


@pytest.mark.asyncio
async def test_get_model_pricing_clearing_pricing_removes_model(monkeypatch):
    """把模型的计费清空（pricing=None）后，该模型不再出现在计费结果里。"""
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager

    provider = LLMProvider(
        provider_name="test-provider",
        provider_type="openai",
        models=[LLMModel(name="was-priced", model="x", pricing={"input": 1})],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )

    endpoint = get_pricing_endpoint()
    assert "was-priced" in (await endpoint()).data

    provider.models[0].pricing = None
    result = await endpoint()
    assert result.suc is True
    assert result.data == {}


def test_pricing_result_serializes_for_response_model():
    """Result[dict[str, ModelPricingInfo]] 可校验并序列化成前端约定的 JSON 形状。"""
    from ATRI.system.webapi.api.tabs.agent import ModelPricingInfo
    from ATRI.system.webapi.base_model import Result

    payload = Result[dict[str, ModelPricingInfo]].ok(
        data={"m": ModelPricingInfo(pricing={"input": 2, "output": 8})},
        info="拿到信息啦!",
    )
    body = payload.model_dump(mode="json")
    assert body["suc"] is True
    assert body["data"]["m"] == {
        "pricing": {"input": 2.0, "output": 8.0, "cache_hit": 0.0},
        "unit_tokens": 1_000_000,
    }


@pytest.mark.asyncio
async def test_route_response_model_keeps_pricing_fields(monkeypatch):
    """路由声明的 response_model 不会丢掉 pricing / unit_tokens 字段。

    这里用 pydantic 按路由声明的类型校验并序列化端点的真实返回值，
    等价于 FastAPI 在响应阶段做的字段过滤；不走 TestClient 是为了避开
    nonebot 全局 lifespan（其 shutdown 会关闭未初始化的 Tortoise 连接）。
    """
    from pydantic import TypeAdapter

    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider, ProviderManager
    from ATRI.system.webapi.api.tabs.agent import router

    provider = LLMProvider(
        provider_name="test-provider",
        provider_type="openai",
        models=[
            LLMModel(
                name="priced",
                model="x",
                pricing={"input": 2.5, "output": 8, "cache_hit": 0.5},
            ),
        ],
    )
    monkeypatch.setattr(
        ProviderManager, "providers", {provider.provider_name: provider}
    )

    route = next(
        r
        for r in router.routes
        if getattr(r, "path", None) == "/agent/get_model_pricing"
    )
    assert route.response_model is not None

    result = await get_pricing_endpoint()()
    body = json.loads(TypeAdapter(route.response_model).dump_json(result))
    assert body["suc"] is True
    assert body["data"]["priced"]["pricing"] == {
        "input": 2.5,
        "output": 8.0,
        "cache_hit": 0.5,
    }
    assert body["data"]["priced"]["unit_tokens"] == 1_000_000
