"""WebUI 的类型下拉与配色必须由后端给出，不在前端另存一份。"""

import pytest


def _endpoint(path: str):
    from ATRI.system.webapi.api.tabs.agent import router

    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", None) == path
    )


@pytest.mark.asyncio
async def test_provider_type_options_carry_label_and_endpoint():
    from ATRI.system.agent.llm import provider_keys

    payload = await _endpoint("/agent/get_provider_type")()

    assert payload.suc is True
    items = payload.data
    by_value = {item["value"]: item for item in items}
    assert set(by_value) == set(provider_keys())
    assert by_value["deepseek"]["label"] == "DeepSeek 官方"
    assert by_value["deepseek"]["endpoint"] == "https://api.deepseek.com"
    assert by_value["openai"]["endpoint"] == ""


@pytest.mark.asyncio
async def test_model_type_options_carry_label_and_color():
    payload = await _endpoint("/agent/get_model_type")()

    assert payload.suc is True
    by_value = {item["value"]: item for item in payload.data}
    assert set(by_value) == {"general", "image", "tts", "embedding", "sys1"}
    assert by_value["general"]["label"] == "通用"
    assert by_value["general"]["color"] == "success"
    assert by_value["sys1"]["color"] == "danger"


@pytest.mark.asyncio
async def test_cache_field_options_include_vendor_default():
    """没有供应商约束时给出全部可选项，空值 = 不发。"""
    payload = await _endpoint("/agent/get_cache_field")()

    assert payload.suc is True
    values = [item["value"] for item in payload.data]
    assert values == ["", "user_id", "user", "prompt_cache_key"]
    assert payload.data[0]["label"] == "不使用"
    assert all(item["locked"] is False for item in payload.data)


async def test_cache_field_is_locked_for_deepseek():
    """DeepSeek 定死 user_id，后端只返回这一项并标记 locked。"""
    payload = await _endpoint("/agent/get_cache_field")(provider_type_name="deepseek")

    assert payload.suc is True
    assert payload.data == [{"value": "user_id", "label": "user_id", "locked": True}]


def test_type_normalization_dedupes():
    from ATRI.system.agent.llm.provider import normalize_model_type

    assert normalize_model_type("general") == ["general"]
    assert normalize_model_type(["general", "general"]) == ["general"]
    assert normalize_model_type(["image", "general"]) == ["image", "general"]
    assert normalize_model_type(None) == []


def test_provider_registry_is_the_single_list():
    """新增供应商只需 register_provider，别处不再有硬编码清单。"""
    from ATRI.system.agent.llm import PROVIDERS, provider_keys, provider_type

    assert provider_keys() == list(PROVIDERS)
    for key, spec in PROVIDERS.items():
        assert provider_type[key] is spec.factory


def test_register_provider_rejects_duplicate_key():
    from ATRI.system.agent.llm.registry import ProviderSpec, register_provider

    with pytest.raises(ValueError):
        register_provider(
            ProviderSpec(key="openai", label="重复", factory=lambda **_: None)
        )
