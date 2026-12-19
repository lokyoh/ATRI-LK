"""U10：异常转用户提示（``friendly_error``）。"""

import pytest

from ATRI import exceptions
from ATRI.exceptions import BaseBotException, PluginError, friendly_error


@pytest.fixture
def tracked(monkeypatch):
    """把落盘换掉，避免往真实 ``data/errors`` 写文件。"""
    calls: list[tuple[str, str]] = []

    def fake_save(prompt: str, content: str) -> str:
        calls.append((prompt, content))
        return "track123"

    monkeypatch.setattr(exceptions, "save_error", fake_save)
    return calls


def test_value_error_is_shown_as_written(tracked):
    """业务代码手写的 ValueError 消息就是人话，原样展示且不落追踪号。"""
    text = friendly_error(ValueError("行动点不足，需要 2 点"), "喂食")

    assert text == "❌ 喂食失败：行动点不足，需要 2 点"
    assert tracked == []


def test_base_bot_exception_shows_prompt(tracked):
    text = friendly_error(PluginError("插件商店索引为空"), "刷新插件列表")

    assert text == "❌ 刷新插件列表失败：插件商店索引为空"
    assert tracked == []


def test_unexpected_error_hides_detail_and_tracks(tracked):
    exc = RuntimeError("sqlite:///data/secret.db 打不开")
    text = friendly_error(exc, "刷新插件列表")

    assert "secret.db" not in text
    assert "RuntimeError" not in text
    assert text.startswith("❌ 刷新插件列表失败：内部错误（追踪号 track123）")
    assert "请稍后重试" in text
    assert len(tracked) == 1
    assert tracked[0][0] == "刷新插件列表"
    assert "RuntimeError" in tracked[0][1]


def test_hint_is_appended(tracked):
    text = friendly_error(
        OSError("boom"), "保存图片", hint="请确认图片链接可访问后再试"
    )

    assert text.endswith("\n请确认图片链接可访问后再试")


def test_empty_value_error_falls_back_to_tracked(tracked):
    """消息为空时没有可用人话，走内部错误分支。"""
    text = friendly_error(ValueError(), "操作")

    assert (
        text
        == "❌ 操作失败：内部错误（追踪号 track123）\n请稍后重试；若持续失败，把追踪号交给维护者查看"
    )
    assert len(tracked) == 1


def test_base_bot_exception_subclass_uses_prompt(tracked):
    class Demo(BaseBotException):
        prompt = "演示错误"

    assert friendly_error(Demo(None), "演示") == "❌ 演示失败：演示错误"
    assert tracked == []
