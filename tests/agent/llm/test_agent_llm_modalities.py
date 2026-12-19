"""S6：模型能力声明与选型。

模态是**能力**，不是用途：通用模型默认只有 text/tool，图片使用点不能拿它
兜底；要让它接图片，必须在 ``modalities`` 里显式声明 image。
"""

import pytest

from ATRI.system.agent.llm.model import (
    SLOTS,
    AgentModelMissingError,
    LLMManager,
    LLMModel,
    ModelRequestError,
    ModelType,
)
from ATRI.system.agent.llm.provider import LLMModel as ProviderModel
from ATRI.system.agent.llm.provider import default_modalities


def _model(name: str, *, modalities: list[str] | None = None) -> LLMModel:
    return LLMModel(
        name=name,
        model=name,
        endpoint="https://example.invalid/v1",
        api_key="k",
        modalities=modalities,
    )


@pytest.fixture()
def manager():
    m = LLMManager()
    yield m
    m.clear_all()


def test_provider_model_normalizes_modalities():
    model = ProviderModel(
        name="m", model="m", type="general", modalities=["Text", "image", "text"]
    )
    assert model.modalities == ["text", "image"]

    with pytest.raises(ValueError, match="未知的模型能力"):
        ProviderModel(name="m", model="m", type="general", modalities=["video"])


def test_default_modalities_follow_type():
    assert default_modalities("general") == ["text", "tool"]
    assert default_modalities("image") == ["text", "image"]
    assert default_modalities("tts") == ["audio"]
    assert default_modalities("embedding") == ["text"]
    assert default_modalities("unknown") == ["text"]


async def test_text_only_model_cannot_fill_vision_slot(manager):
    manager.register_model(_model("text-only"), ModelType.GENERAL.value)

    assert not manager.has_slot("vision")
    assert manager.model_for_slot("vision") is None
    with pytest.raises(AgentModelMissingError, match="图片理解"):
        await manager.call_agent("vision", "看图")


def test_general_model_with_explicit_image_can_backfill(manager):
    manager.register_model(
        _model("general-image", modalities=["text", "image", "tool"]),
        ModelType.GENERAL.value,
    )

    assert manager.has_slot("vision")
    assert manager.model_for_slot("vision").name == "general-image"


def test_image_model_is_used_before_general_fallback(manager):
    manager.register_model(
        _model("general-image", modalities=["text", "image"]),
        ModelType.GENERAL.value,
    )
    manager.register_model(_model("image-only"), ModelType.IMAGE.value)

    assert manager.model_for_slot("vision").name == "image-only"
    assert manager.set_preferred("vision", "general-image") is True
    assert manager.model_for_slot("vision").name == "general-image"


def test_preferred_model_without_modality_is_rejected(manager):
    manager.register_model(_model("text-only"), ModelType.GENERAL.value)
    manager.register_model(_model("image-only"), ModelType.IMAGE.value)

    assert manager.set_preferred("vision", "text-only") is False
    assert manager.get_preferred("vision") == ""


async def test_call_model_by_type_reports_skipped_models(manager):
    manager.register_model(
        _model("text-only", modalities=["text"]), ModelType.IMAGE.value
    )

    with pytest.raises(ModelRequestError, match="没有支持 image 能力"):
        await manager.call_model_by_type(ModelType.IMAGE, "看图", modality="image")


def test_multi_type_registration_unions_modalities(manager):
    manager.register_model(_model("dual"), ModelType.GENERAL.value)
    manager.register_model(_model("dual"), ModelType.IMAGE.value)

    model = manager.get_model("dual")
    assert {"text", "tool", "image"} <= set(model.modalities)


def test_slot_modality_is_declared():
    assert SLOTS["vision"].modality == "image"
    assert SLOTS["tts"].modality == "audio"
    assert SLOTS["embedding"].modality == "text"
    assert SLOTS["chat"].modality == "text"
