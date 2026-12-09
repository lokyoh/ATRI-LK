"""缓存标识：atri-{设备}-{调用方}，只有调用方是外部传入的。"""

import pytest

from ATRI.system.agent.llm.model import APP_ID_MAX, cache_identity


def test_format_is_atri_device_app():
    assert cache_identity("think", "dev12345") == "atri-dev12345-think"
    assert cache_identity("memoryadd", "abc1") == "atri-abc1-memoryadd"


def test_without_app_id_nothing_is_sent():
    """没有调用方标识就不发——宁可不用缓存，也不落到别人的前缀上。"""
    assert cache_identity("", "dev12345") is None
    assert cache_identity(None, "dev12345") is None


def test_non_alnum_is_rejected():
    assert cache_identity("th ink", "dev12345") is None
    assert cache_identity("think-1", "dev12345") is None
    assert cache_identity("思考", "dev12345") is None
    assert cache_identity("think", "dev-12345") is None


def test_overlong_app_id_is_rejected():
    assert cache_identity("x" * (APP_ID_MAX + 1), "dev12345") is None
    assert (
        cache_identity("x" * APP_ID_MAX, "dev12345")
        == f"atri-dev12345-{'x' * APP_ID_MAX}"
    )


@pytest.mark.parametrize(
    "app_id",
    [
        "think",
        "chat",
        "judge",
        "vision",
        "summary",
        "home",
        "outfit",
        "profile",
        "schedule",
        "memoryquery",
        "memoryadd",
        "memorysummary",
        "memorymerge",
        "memoryvector",
        "tts",
        "feed",
        "lkpet",
        "sys1",
    ],
)
def test_every_call_site_app_id_is_legal(app_id):
    """所有通用模型调用处填的标识都得能拼出缓存键。"""
    assert cache_identity(app_id, "dev12345") == f"atri-dev12345-{app_id}"
