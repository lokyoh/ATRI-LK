"""模型分类与使用点选型。

一个模型只按能力分类（通用 / 图片 / 语音 / 向量 / sys1），同一分类被多个
使用点复用；每个使用点自己选模型，缓存前缀是「设备标识-使用点」。
"""

import pytest

from ATRI.system.agent.llm.model import (
    SLOT_SPECS,
    SLOTS,
    LLMManager,
    LLMModel,
    ModelType,
)


def _model(name: str) -> LLMModel:
    return LLMModel(
        name=name, model=name, endpoint="https://example.invalid/v1", api_key="k"
    )


@pytest.fixture()
def manager():
    m = LLMManager()
    m.device_id = "dev12345"
    m.register_model(_model("g1"), ModelType.GENERAL.value)
    m.register_model(_model("g2"), ModelType.GENERAL.value)
    m.register_model(_model("i1"), ModelType.IMAGE.value)
    m.register_model(_model("e1"), ModelType.EMBEDDING.value)
    yield m
    m.clear_all()


def test_model_types_collapse_to_capabilities():
    """分类只剩五种；旧名字退化成同一成员，不新增取值。"""
    assert [mt.value for mt in ModelType] == [
        "general",
        "image",
        "tts",
        "embedding",
        "sys1",
    ]
    assert ModelType.GENERAL.value == "general"
    assert ModelType.SYSTEMONE.value == "sys1"


def test_every_slot_points_at_a_real_capability():
    values = {mt.value for mt in ModelType}
    for spec in SLOT_SPECS:
        assert spec.capabilities, spec.key
        assert set(spec.capabilities) <= values, spec.key


def test_slot_keys_are_cache_safe():
    """使用点标识会进缓存前缀，必须是不含分隔符的英文数字。"""
    for spec in SLOT_SPECS:
        assert spec.key.isalnum(), spec.key
        assert len(spec.key) <= 64, spec.key


def test_default_selection_follows_registration(manager):
    """没有指定时按注册顺序取第一个，同样的调用每次落到同一个模型。"""
    assert manager.model_for_slot("think").name == "g1"
    assert manager.model_for_slot("think").name == "g1"


def test_slot_preference_is_independent(manager):
    """每个使用点各选各的：思考换模型不影响聊天。"""
    assert manager.set_preferred("think", "g2") is True
    assert manager.model_for_slot("think").name == "g2"
    assert manager.model_for_slot("chat").name == "g1"


def test_preference_rejects_wrong_capability(manager):
    """图片模型不能被塞进思考使用点。"""
    assert manager.set_preferred("think", "i1") is False
    assert manager.model_for_slot("think").name == "g1"


def test_vision_accepts_general_or_image(manager):
    assert manager.model_for_slot("vision").name == "i1"
    # S6：通用模型默认没有 image 能力，不能拿纯文本模型兜底图片。
    assert manager.set_preferred("vision", "g1") is False
    assert manager.model_for_slot("vision").name == "i1"


def test_slot_without_capability_is_missing(manager):
    """没有语音模型时，语音使用点应被判定为缺失，而不是借用通用模型。"""
    assert manager.model_for_slot("tts") is None
    assert manager.has_slot("tts") is False


def test_unknown_slot_is_rejected(manager):
    assert manager.get_preferred("nope") == ""
    assert manager.set_preferred("nope", "g1") is False
    assert "nope" not in SLOTS


def test_embedding_identity_uses_slot_preference(manager):
    assert manager.embedding_identity() == ("e1", "e1")
    manager.set_preferred("embedding", "e1")
    assert manager.embedding_identity() == ("e1", "e1")
