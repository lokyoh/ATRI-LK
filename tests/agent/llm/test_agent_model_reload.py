"""WebUI 改完 provider/model 后，运行时模型必须立刻跟着换。

``ProviderManager`` 只保存“配置里有哪些模型”，真正被调用的是
``llm_manager`` 里注册的实例；agent 配置页的下拉选项也取自
``llm_manager``。若保存 provider 时只重载 ``ProviderManager``，新增、
删除或修改的模型在重启前都不会生效。
"""

import importlib

import pytest


@pytest.fixture
def isolated_model_state(tmp_path, monkeypatch):
    """把 provider.yml 指到临时文件，并在用例结束后还原全局模型状态。"""
    config_module = importlib.import_module("ATRI.system.agent.config")
    from ATRI.system.agent.llm import llm_manager
    from ATRI.system.agent.llm.provider import ProviderManager

    providers = dict(ProviderManager.providers)
    models = dict(llm_manager._models)
    typed_models = {
        key: list(value) for key, value in llm_manager._typed_models.items()
    }
    preferred = dict(llm_manager._preferred)
    provider_file = tmp_path / "provider.yml"
    monkeypatch.setattr(config_module, "PROVIDER_CONFIG_FILE", provider_file)

    yield provider_file

    ProviderManager.providers = providers
    llm_manager._models = models
    llm_manager._typed_models = typed_models
    llm_manager._preferred = preferred


def _provider(
    name: str, model_name: str, temperature: float = 0.7, type_: str = "general"
):
    from ATRI.system.agent.llm.provider import LLMModel, LLMProvider

    return LLMProvider(
        provider_name=name,
        provider_type="openai",
        url="https://example.invalid/v1",
        api_key="",
        models=[
            LLMModel(
                name=model_name,
                model="test-chat",
                temperature=temperature,
                type=type_,
            )
        ],
    )


def test_save_provider_config_registers_new_models(isolated_model_state):
    from ATRI.system.agent.llm import llm_manager
    from ATRI.system.agent.llm.provider import ProviderManager

    provider = _provider("__reload_test__", "__reload_test__/chat")
    ProviderManager.providers = {provider.provider_name: provider}

    ProviderManager.save_provider_config()

    names = [model.name for model in llm_manager.get_models("general")]
    assert "__reload_test__/chat" in names


def test_save_provider_config_updates_agent_model_options(isolated_model_state):
    from ATRI.system.agent.config import _model_options
    from ATRI.system.agent.llm.provider import ProviderManager

    provider = _provider("__reload_test__", "__reload_test__/chat")
    ProviderManager.providers = {provider.provider_name: provider}

    ProviderManager.save_provider_config()

    values = [option["value"] for option in _model_options("chat")]
    assert "__reload_test__/chat" in values


def test_save_provider_config_refreshes_model_parameters(isolated_model_state):
    from ATRI.system.agent.llm import llm_manager
    from ATRI.system.agent.llm.provider import ProviderManager

    provider = _provider("__reload_test__", "__reload_test__/chat", temperature=0.2)
    ProviderManager.providers = {provider.provider_name: provider}
    ProviderManager.save_provider_config()

    # save 会按磁盘内容重建 ProviderManager，必须改重建后的对象
    current = ProviderManager.providers["__reload_test__"]
    current.models[0].temperature = 1.2
    ProviderManager.save_provider_config()

    model = llm_manager.get_model("__reload_test__/chat")
    assert model is not None
    assert model.temperature == 1.2


def test_save_provider_config_keeps_preferred_model(isolated_model_state, monkeypatch):
    from ATRI.system.agent.config import config
    from ATRI.system.agent.llm import llm_manager
    from ATRI.system.agent.llm.provider import ProviderManager

    model_name = "__reload_test__/chat"
    provider = _provider("__reload_test__", model_name, type_="general")
    ProviderManager.providers = {provider.provider_name: provider}
    monkeypatch.setattr(
        config,
        "get",
        lambda key: model_name if key == "model_chat" else "",
    )

    ProviderManager.save_provider_config()

    # model_chat 现在指「聊天使用点」，能力类型是通用。
    assert llm_manager.get_preferred("chat") == model_name
