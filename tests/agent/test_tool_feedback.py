"""工具回填：超长结果截断落盘、异常带类型与原因。"""

from __future__ import annotations

import os
import time

import pytest

from ATRI.system.agent.agent import action_executor as executor_mod
from ATRI.system.agent.agent.action_executor import (
    MAX_ERROR_CHARS,
    MAX_RESULT_CHARS,
    ActionExecutor,
    CallResult,
    _bounded_result,
    _error_detail,
    _Prepared,
)
from ATRI.system.agent.agent.function_calling import FunctionCallingData


def _item(name: str = "search", chat_id: str = "c1") -> _Prepared:
    data = FunctionCallingData("u1", chat_id, None, {}, None)
    return _Prepared(
        index=0,
        raw_name=name,
        name=name,
        func=None,
        data=data,
        action="",
        returns_data=True,
        parallel_safe=True,
    )


@pytest.fixture()
def agent_path(tmp_path, monkeypatch):
    from ATRI.system.agent.service import plugin

    path = tmp_path / "agent"
    monkeypatch.setattr(plugin, "_path", path)
    return path


class TestResultBounding:
    def test_short_result_untouched(self):
        assert _bounded_result(_item(), "hello") == "hello"

    def test_exactly_at_limit_untouched(self):
        text = "a" * MAX_RESULT_CHARS
        assert _bounded_result(_item(), text) == text

    def test_long_result_is_truncated(self, agent_path):
        text = "正文" * (MAX_RESULT_CHARS // 2 + 100)
        out = _bounded_result(_item(), text)

        assert len(out) < len(text)
        assert "已截断" in out
        assert f"共 {len(text)} 字" in out
        assert out.startswith(text[: executor_mod.RESULT_PREVIEW_CHARS])

    def test_long_result_spills_full_text(self, agent_path):
        text = "x" * (MAX_RESULT_CHARS + 200)
        out = _bounded_result(_item("search", chat_id="g9"), text)

        files = list((agent_path / "chat" / "g9" / "tool").glob("*.txt"))
        assert len(files) == 1
        assert files[0].read_text(encoding="utf-8") == text
        assert "全文见" in out
        assert "用 read 读取" in out

    def test_empty_chat_id_still_spills(self, agent_path):
        text = "y" * (MAX_RESULT_CHARS + 10)
        _bounded_result(_item(chat_id=""), text)

        assert list((agent_path / "chat" / "_" / "tool").glob("*.txt"))

    def test_non_string_result_is_bounded(self, agent_path):
        value = {"k": "v" * MAX_RESULT_CHARS}
        out = _bounded_result(_item(), value)

        assert "已截断" in out
        assert list((agent_path / "chat" / "c1" / "tool").glob("*.txt"))

    def test_spill_failure_falls_back_to_truncation(self, monkeypatch):
        from ATRI.system.agent.service import plugin

        def boom():
            raise OSError("磁盘满了")

        monkeypatch.setattr(plugin, "get_path", boom)
        text = "z" * (MAX_RESULT_CHARS + 50)
        out = _bounded_result(_item(), text)

        assert "已截断" in out
        assert "未能保存" in out

    def test_read_result_is_not_spilled(self, agent_path):
        """read 自己就能分页，别再落一份全文。"""
        text = "一行内容\n" * (MAX_RESULT_CHARS // 2)
        out = _bounded_result(_item("read", chat_id="c9"), text)

        assert "已截断" in out
        assert "start/end" in out
        assert not list((agent_path / "chat" / "c9" / "tool").glob("*.txt"))


class TestErrorDetail:
    def test_type_and_message_kept(self):
        result = CallResult(name="x", ok=False, error="bad", error_type="ValueError")
        assert _error_detail(result) == "ValueError: bad"

    def test_missing_type_falls_back_to_message(self):
        result = CallResult(name="x", ok=False, error="bad")
        assert _error_detail(result) == "bad"

    def test_empty_error_still_readable(self):
        result = CallResult(name="x", ok=False, error="", error_type="KeyError")
        assert _error_detail(result) == "KeyError"

    def test_local_paths_are_redacted(self):
        result = CallResult(
            name="x",
            ok=False,
            error=r"打不开 C:\Users\someone\secret.txt",
            error_type="FileNotFoundError",
        )
        detail = _error_detail(result)
        assert "someone" not in detail
        assert "<路径>" in detail

    def test_posix_home_is_redacted(self):
        result = CallResult(
            name="x",
            ok=False,
            error="missing /home/alice/data.json",
            error_type="OSError",
        )
        assert "alice" not in _error_detail(result)

    def test_long_error_is_truncated(self):
        result = CallResult(
            name="x", ok=False, error="e" * 1000, error_type="RuntimeError"
        )
        detail = _error_detail(result)
        assert "RuntimeError: " in detail
        assert len(detail) <= len("RuntimeError: ") + MAX_ERROR_CHARS

    def test_newlines_collapsed(self):
        result = CallResult(name="x", ok=False, error="a\n\nb\tc", error_type="E")
        assert _error_detail(result) == "E: a b c"


class TestDescribe:
    def test_success_renders_value(self):
        item = _item("tree")
        out = ActionExecutor._describe(
            item, CallResult(name="tree", ok=True, value="a/b")
        )
        assert out == "调用tree成功,返回:a/b"

    def test_success_without_value_is_completion(self):
        item = _item("love")
        out = ActionExecutor._describe(
            item, CallResult(name="love", ok=True, side_effect=True)
        )
        assert out == "调用love完成"

    def test_failure_carries_reason(self):
        item = _item("plan")
        out = ActionExecutor._describe(
            item,
            CallResult(
                name="plan", ok=False, error="参数越界", error_type="ValueError"
            ),
        )
        assert "ValueError: 参数越界" in out
        assert "重写" in out

    def test_timeout_keeps_short_hint(self):
        item = _item("recall")
        out = ActionExecutor._describe(
            item, CallResult(name="recall", ok=False, error="timeout")
        )
        assert out == "调用recall超时,请勿再次调用"

    def test_side_effect_failure_is_silent(self):
        item = _item("say")
        out = ActionExecutor._describe(
            item, CallResult(name="say", ok=False, error="boom", side_effect=True)
        )
        assert out == ""

    def test_long_success_is_bounded(self, agent_path):
        item = _item("read")
        text = "q" * (MAX_RESULT_CHARS + 1)
        out = ActionExecutor._describe(
            item, CallResult(name="read", ok=True, value=text)
        )

        assert len(out) < len(text)
        assert "已截断" in out


class TestCleanup:
    def test_old_txt_is_removed_fresh_kept(self, tmp_path):
        from ATRI.system.agent.agent.daily_task import _cleanup_chat_files

        tool_dir = tmp_path / "chat" / "c1" / "tool"
        tool_dir.mkdir(parents=True)
        old = tool_dir / "read-1.txt"
        fresh = tool_dir / "read-2.txt"
        old.write_text("x", encoding="utf-8")
        fresh.write_text("y", encoding="utf-8")
        stale = time.time() - 40 * 24 * 3600
        os.utime(old, (stale, stale))

        removed = _cleanup_chat_files(tmp_path / "chat")

        assert removed == 1
        assert not old.exists()
        assert fresh.exists()
