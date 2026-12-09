"""正文没调用功能时的提醒（forgot-send）。

回归的问题：模型把要说的话写在正文里、一个功能都不调，于是这一轮什么都没
发出去。聊天里表现为「她突然不理人」，日志里也看不出异常——因为解析没报错、
功能没报错，只是没有 ``say``。

现在的约定：**只提醒一次（最多两次），不代发**。替它发等于替它决定内容，
而正文里也可能只是思考过程。
"""

import pytest


def _brain():
    from ATRI.system.agent.brain import thinking

    return thinking


# ---------------------------------------------------------- 正文像不像话


@pytest.mark.parametrize(
    "text",
    [
        "诶，海盐你怎么了",
        "今天好累啊……",
        "呜…被醉汉撞了一下",
        "嗯",
    ],
)
def test_looks_like_reply_accepts_normal_sentences(text):
    assert _brain().looks_like_reply(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  ",
        "。",
        "，！？",
        "#今日穿搭",
        "思考：她在问我",
        "分析一下这句话",
        "说明一下",
        "注：这里要注意",
        "（想了想）",
        "(thinking)",
    ],
)
def test_looks_like_reply_rejects_thoughts(text):
    assert _brain().looks_like_reply(text) is False


# ------------------------------------------------------ 是否该提醒


def test_remind_when_plain_text_without_calls():
    b = _brain()

    assert b.should_remind_forgot_send("诶，你怎么了", [], [], reminded=0) is True


def test_no_reminder_when_there_are_calls():
    b = _brain()
    calls = [{"function": "say", "args": {"msg": "hi"}}]

    assert b.should_remind_forgot_send("正文", calls, [], reminded=0) is False


def test_no_reminder_when_there_are_parse_issues():
    """解析问题已经回填给模型了，不必再叠一条提醒。"""
    b = _brain()

    assert b.should_remind_forgot_send("正文", [], ["第 1 行无法解析"], 0) is False


def test_no_reminder_for_thought_like_text():
    b = _brain()

    assert (
        b.should_remind_forgot_send("思考：她好像不高兴", [], [], reminded=0) is False
    )


def test_no_reminder_after_message_was_sent():
    """已经发过言时，没有调用的收尾轮是正常结束，不是「忘了发」。"""
    b = _brain()

    assert (
        b.should_remind_forgot_send(
            "好了，说完了", [], [], reminded=0, already_sent=True
        )
        is False
    )


def test_reminder_stops_after_limit():
    b = _brain()

    assert (
        b.should_remind_forgot_send("正文", [], [], reminded=b.MAX_FORGOT_SEND) is False
    )


def test_reminder_limit_is_small():
    """提醒次数必须有上限：模型不改的话，再循环只是白烧 token。"""
    b = _brain()

    assert 1 <= b.MAX_FORGOT_SEND <= 3


# ------------------------------------------------ 提示词内容


def test_hint_mentions_say_and_ending():
    hint = _brain().FORGOT_TO_SEND_HINT

    assert "say" in hint
    assert "不要再输出任何功能调用" in hint
    assert "不会发送" in hint


def test_hint_does_not_write_the_reply_for_it():
    """提醒语本身不能包含可发送的台词——那等于替它说话。"""
    hint = _brain().FORGOT_TO_SEND_HINT

    assert not hint.startswith("诶")
    assert "intent=" in hint, "要示范调用格式，但只示范空壳"
    assert "钓鱼" not in hint
