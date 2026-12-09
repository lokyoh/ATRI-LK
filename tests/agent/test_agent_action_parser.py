"""动作解释器（action_parser）与 thinking 接线的回归用例。

模型输出经常偏离约定：字符串里直接换行、裸字符串、块里夹说明、拆成多个
代码块、DSML 原生调用……这些以前会让整轮思考直接抛异常。用例覆盖解析容错
与参数校验两条线，以及 do_action 把问题回填给模型的接线。
"""

import asyncio
from typing import ClassVar

FENCE = "\x60" * 3


def _block(*lines: str) -> str:
    """拼一个带 text 标注的代码块。"""
    return "\n".join([FENCE + "text", *lines, FENCE])


def _parse(text: str):
    from ATRI.system.agent.brain.action_parser import split_response

    return split_response(text)


# ---- 解析容错 ----


def test_string_with_real_newline():
    content, calls, issues = _parse(_block('send_message(msg="第一段\n第二段")'))
    assert issues == []
    assert calls == [
        {"function": "send_message", "args": {"msg": "第一段\n第二段"}, "line": 1}
    ]
    assert content == ""


def test_bare_string_value_falls_back():
    _, calls, _ = _parse(_block("send_message(msg=你好 呀)"))
    assert calls[0]["args"] == {"msg": "你好 呀"}


def test_full_width_quotes():
    _, calls, issues = _parse(_block("send_message(msg=“你好”)"))
    assert issues == []
    assert calls[0]["args"] == {"msg": "你好"}


def test_prose_inside_block_is_skipped():
    _, calls, issues = _parse(_block("先想想", 'send_message(msg="hi")', "再确认"))
    assert issues == []
    assert [c["function"] for c in calls] == ["send_message"]


def test_call_spanning_lines():
    _, calls, issues = _parse(_block("send_message(", '    msg="hi"', ")"))
    assert issues == []
    assert calls[0]["args"] == {"msg": "hi"}


def test_multiple_blocks_are_merged():
    text = "\n".join(
        [
            "叙述A",
            _block('send_message(msg="a")'),
            "叙述B",
            _block('change_favorability(name="亚托莉", num=5)'),
        ]
    )
    content, calls, issues = _parse(text)
    assert issues == []
    assert [c["function"] for c in calls] == ["send_message", "change_favorability"]
    assert "叙述A" in content and "叙述B" in content


def test_bullet_prefixed_calls():
    _, calls, _ = _parse(_block('- send_message(msg="hi")', "- stop_thinking()"))
    assert [c["function"] for c in calls] == ["send_message", "stop_thinking"]


def test_bad_call_does_not_swallow_block():
    _, calls, issues = _parse(
        _block('send_message(msg="ok")', 'send_message("位置参数")')
    )
    assert [c["function"] for c in calls] == ["send_message"]
    assert len(issues) == 1
    assert "send_message" in issues[0]


def test_unclosed_paren_reports_issue():
    _, calls, issues = _parse(_block('send_message(msg="没有收尾"'))
    assert calls == []
    assert issues and "没有闭合" in issues[0]


def test_dsml_native_calls_are_extracted_and_stripped():
    text = (
        "<｜｜DSML｜｜tool_calls>\n"
        '<｜｜DSML｜｜invoke name="send_message">\n'
        '<｜｜DSML｜｜parameter name="msg" string="true">你好</｜｜DSML｜｜parameter>\n'
        "</｜｜DSML｜｜invoke>\n"
        "</｜｜DSML｜｜tool_calls>"
    )
    content, calls, issues = _parse(text)
    assert issues == []
    assert calls == [{"function": "send_message", "args": {"msg": "你好"}, "line": 0}]
    assert "DSML" not in content


def test_empty_and_none_input():
    for text in ("", None):
        content, calls, issues = _parse(text)
        assert (content, calls, issues) == ("", [], [])


# ---- 不带代码块的裸调用（当前约定） ----

_parse_bare = _parse


def test_bare_calls_are_parsed_without_fence():
    content, calls, issues = _parse_bare(
        '我想打个招呼。\nsend_message(msg="你好")\nstop_thinking()'
    )
    assert issues == []
    assert [c["function"] for c in calls] == ["send_message", "stop_thinking"]
    assert calls[0]["args"] == {"msg": "你好"}
    assert content == "我想打个招呼。"


def test_bare_call_keeps_prose_and_does_not_eat_english_parens():
    content, calls, issues = _parse_bare(
        'Note (this is fine) 和 (中文括号) 都不是调用\nsend_message(msg="hi")'
    )
    assert issues == []
    assert [c["function"] for c in calls] == ["send_message"]
    assert "Note (this is fine)" in content


def test_bare_call_must_own_its_line():
    """行首之外、或右括号后还有半句的，都不算调用，原样留在正文里。"""
    for text in (
        '我想要 send_message(msg="hi") 这样',
        'send_message(msg="hi") 然后我就说了',
    ):
        content, calls, issues = _parse_bare(text)
        assert calls == [] and issues == []
        assert content == text


def test_bare_call_with_bullet_prefix():
    _, calls, _ = _parse_bare('- send_message(msg="a")\n1. stop_thinking()')
    assert [c["function"] for c in calls] == ["send_message", "stop_thinking"]


def test_unknown_function_is_still_treated_as_call():
    """未注册的功能名也要认作调用，好让 do_action 回填「未知的功能」。

    若当成正文悄悄丢掉，模型会以为自己调用成功，回复里就会出现「已经帮你做了」。
    """
    content, calls, issues = _parse_bare("unknown_func(a=1)")
    assert [c["function"] for c in calls] == ["unknown_func"]
    assert issues == []
    assert content == ""


def test_legacy_code_block_still_works():
    """旧版约定（调用包在 ```text 代码块里）必须继续兼容。"""
    content, calls, issues = _parse_bare('思考\n```text\nsend_message(msg="hi")\n```')
    assert issues == []
    assert calls[0]["args"] == {"msg": "hi"}
    assert content == "思考"


def test_unclosed_fence_does_not_crash():
    content, calls, issues = _parse_bare('思考\n```text\nsend_message(msg="hi")')
    assert issues == []
    assert [c["function"] for c in calls] == ["send_message"]
    assert "思考" in content


# ---- 参数校验 ----


class _Arg:
    def __init__(self, name: str, type_name: str):
        self.name = name
        self.type = type_name


class _Func:
    def __init__(self, args):
        self.args = args


def _normalize(args_decl, given):
    from ATRI.system.agent.brain.action_parser import normalize_args

    return normalize_args(_Func(args_decl), given)


def test_unknown_arg_is_rejected_with_hint():
    clean, issues = _normalize([_Arg("msg", "str")], {"message": "hi"})
    assert clean == {}
    assert "「message」不存在" in issues[0] and "msg" in issues[0]


def test_int_and_float_coercion():
    clean, issues = _normalize(
        [_Arg("num", "int"), _Arg("rate", "float")], {"num": "5", "rate": "0.5"}
    )
    assert issues == []
    assert clean == {"num": 5, "rate": 0.5}


def test_bad_int_is_reported():
    _, issues = _normalize([_Arg("num", "int")], {"num": "很多"})
    assert issues and "需要 int" in issues[0]


def test_list_int_from_literal_and_separators():
    cases = (("[1,2]", [1, 2]), ("1、2，3", [1, 2, 3]), ('["3", "4"]', [3, 4]))
    for raw, expect in cases:
        clean, issues = _normalize([_Arg("ids", "list[int]")], {"ids": raw})
        assert issues == [], raw
        assert clean["ids"] == expect, raw


def test_bool_coercion():
    clean, issues = _normalize([_Arg("flag", "bool")], {"flag": "true"})
    assert issues == [] and clean == {"flag": True}
    clean, _ = _normalize([_Arg("flag", "bool")], {"flag": "否"})
    assert clean == {"flag": False}


def test_no_declared_args_passes_through():
    clean, issues = _normalize([], {"extra": 1})
    assert clean == {"extra": 1} and issues == []


def test_str_coercion_from_number():
    clean, issues = _normalize([_Arg("msg", "str")], {"msg": 42})
    assert issues == [] and clean == {"msg": "42"}


# ---- thinking 接线 ----


def _dummy_fc():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCalling,
        FunctionCallingArg,
        FunctionCallingManager,
    )

    class DummySend(FunctionCalling):
        function_name = "dummy_send"
        description = "测试用发送"
        args: ClassVar = [
            FunctionCallingArg(name="msg", _type="str", description="内容")
        ]

        @staticmethod
        async def call(data):
            return "ok:" + str(data.data.get("msg"))

    class DummyNotify(FunctionCalling):
        function_name = "dummy_notify"
        description = "测试用无返回动作"
        args: ClassVar = []

        @staticmethod
        async def call(data):
            return None

    FunctionCallingManager.function_calling["dummy_send"] = DummySend
    FunctionCallingManager.function_calling["dummy_notify"] = DummyNotify
    return FunctionCallingManager


def test_do_action_runs_valid_call(monkeypatch):
    from ATRI.system.agent.brain.thinking import ThinkingModel

    manager = _dummy_fc()
    monkeypatch.setattr(manager, "is_available", lambda *a, **k: True)
    back, keep_thinking = asyncio.run(
        ThinkingModel.do_action(
            [{"function": "dummy_send", "args": {"msg": "hi"}, "line": 1}],
            "",
            "",
            None,
            None,
        )
    )
    assert any("ok:hi" in line for line in back)
    assert keep_thinking is True


def test_do_action_none_result_completes_and_stops(monkeypatch):
    """无返回数据的调用只回「调用完成」，并结束本轮思考。"""
    from ATRI.system.agent.brain.thinking import ThinkingModel

    manager = _dummy_fc()
    monkeypatch.setattr(manager, "is_available", lambda *a, **k: True)
    back, keep_thinking = asyncio.run(
        ThinkingModel.do_action(
            [{"function": "dummy_notify", "args": {}, "line": 1}],
            "",
            "",
            None,
            None,
        )
    )
    assert back == ["调用dummy_notify完成"]
    assert keep_thinking is False


def test_do_action_feeds_back_arg_issues(monkeypatch):
    from ATRI.system.agent.brain.thinking import ThinkingModel

    manager = _dummy_fc()
    monkeypatch.setattr(manager, "is_available", lambda *a, **k: True)
    back, keep_thinking = asyncio.run(
        ThinkingModel.do_action(
            [{"function": "dummy_send", "args": {"message": "hi"}, "line": 1}],
            "",
            "",
            None,
            None,
        )
    )
    assert len(back) == 1
    assert "参数不合规" in back[0] and "message" in back[0]
    assert keep_thinking is True


def test_do_action_feeds_back_parse_issues(monkeypatch):
    from ATRI.system.agent.brain.thinking import ThinkingModel

    manager = _dummy_fc()
    monkeypatch.setattr(manager, "is_available", lambda *a, **k: True)
    back, keep_thinking = asyncio.run(
        ThinkingModel.do_action([], "", "", None, None, ["第 1 行不是完整的功能调用"])
    )
    assert len(back) == 1
    assert "无法解析" in back[0]
    assert keep_thinking is True


def test_process_resp_never_raises():
    from ATRI.system.agent.brain.thinking import ThinkingModel

    assert asyncio.run(ThinkingModel.process_resp(None)) == ("", [], [])
    content, calls, issues = asyncio.run(
        ThinkingModel.process_resp(_block('send_message(msg="hi")'))
    )
    assert content == "" and issues == []
    assert calls[0]["function"] == "send_message"
