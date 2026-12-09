"""写侧护栏：好感度夹紧、画像只能改自己。

两条都是「模型给什么就写什么」的放任式实现，越界后果落在下游：
love 被签到抽卡按 love/100 当概率用，画像每轮都进提示词影响她对第三人的判断。
"""

import asyncio

import pytest

USER_A = "990001001"
USER_B = "990001002"
_TEST_IDS = (USER_A, USER_B)


@pytest.fixture(autouse=True)
def registered():
    from ATRI.system.agent.agent.function_calling import register_function_calling

    register_function_calling()


@pytest.fixture(autouse=True)
def cleanup():
    from ATRI.system.agent.agent.database import user_table

    def _drop():
        for uid in _TEST_IDS:
            user_table.delete((("ID",), (uid,)))

    _drop()
    yield
    _drop()


def _seed(uid, **kwargs):
    from ATRI.system.agent.agent.user import get_user_info, save_user_info

    info = get_user_info(uid)
    for key, value in kwargs.items():
        setattr(info, key, value)
    save_user_info(uid, info)
    return info


def _call(func, sender_id="", **kwargs):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )

    data = FunctionCallingData(
        sender_id=sender_id, chat_id="", sender=None, data=dict(kwargs)
    )
    return asyncio.run(FunctionCallingManager.call(func, data))


def _call_direct(func, sender_id="", **kwargs):
    """绕过可用性判定，直接调功能体（profile 需要画像模型，本机没有）。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )

    data = FunctionCallingData(
        sender_id=sender_id, chat_id="", sender=None, data=dict(kwargs)
    )
    cls = FunctionCallingManager.function_calling[func]
    return asyncio.run(cls.call(data))


def _love(uid):
    from ATRI.system.agent.agent.user import get_user_info

    return get_user_info(uid).love


# ------------------------------------------------------------ 好感度夹紧


def test_love_clamped_at_upper_bound():
    _seed(USER_A, love=990)

    _call("love", sender_id=USER_A, num=100)

    assert _love(USER_A) == 1000


def test_love_clamped_at_lower_bound():
    _seed(USER_A, love=-990)

    _call("love", sender_id=USER_A, num=-100)

    assert _love(USER_A) == -1000


def test_love_normal_change_kept():
    _seed(USER_A, love=50)

    text = _call("love", sender_id=USER_A, num=10)

    assert _love(USER_A) == 60
    assert "当前值：60" in text


# ------------------------------------------------------------ 画像归属


def test_profile_change_rejects_other_user():
    """画像每轮整段进提示词，改别人的等于改写她对第三人的判断。"""
    _seed(USER_B, profile="原本的印象")

    text = _call_direct(
        "profile",
        sender_id=USER_A,
        opt="change",
        user_id=USER_B,
        profile_change="改成坏话",
    )

    assert "只能修改你自己" in text
    from ATRI.system.agent.agent.user import get_user_info

    assert get_user_info(USER_B).profile == "原本的印象"


def test_profile_change_rejects_empty_user():
    text = _call_direct(
        "profile", sender_id=USER_A, opt="change", user_id="", profile_change="随便写"
    )

    assert "只能修改你自己" in text


def test_profile_change_allows_self():
    """自己的画像放行：走到画像模型那一步（本机无画像模型时返回 None）。"""
    _seed(USER_A)

    text = _call_direct(
        "profile",
        sender_id=USER_A,
        opt="change",
        user_id=USER_A,
        profile_change="记一下",
    )

    assert "只能修改你自己" not in text
