"""用户别名系统与「查人」功能调用。

要解决的事：群友的名字、外号、QQ 号在对话里混着出现，她得能对上号。
别名存在 `User.alias` 里，找人的入口统一成 `find_user`：
QQ 号 → 别名 → 昵称 → 部分 QQ 号 → 昵称/别名/画像包含。
"""

import asyncio

import pytest

# 用假 QQ 号，避开 ``__`` 前缀（那种 ID 会被 list_known_users 跳过）。
USER_A = "990000001"
USER_B = "990000002"
USER_C = "990000003"
_TEST_IDS = (USER_A, USER_B, USER_C)


@pytest.fixture(autouse=True)
def registered():
    """功能调用表由启动流程注册，单测里手动注册一次。"""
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
    """建一条用户记录并填入字段（save 只更新已有行，所以先 get 一次）。"""
    from ATRI.system.agent.agent.user import get_user_info, save_user_info

    info = get_user_info(uid)
    for key, value in kwargs.items():
        setattr(info, key, value)
    save_user_info(uid, info)
    return info


def _user():
    from ATRI.system.agent.agent import user

    return user


# ------------------------------------------------------------ 别名的增删


def test_normalize_alias_trims_and_truncates():
    u = _user()

    assert u.normalize_alias("  小  A  ") == "小 A"
    assert len(u.normalize_alias("长" * 100)) == u.ALIAS_MAX_LEN
    assert u.normalize_alias("") == ""


def test_add_alias_then_find_by_it():
    u = _user()
    _seed(USER_A)

    ok, message = u.add_alias(USER_A, "小A")

    assert ok is True
    assert "小A" in message
    assert u.get_aliases(USER_A) == ["小A"]
    assert u.find_user("小A")["user_id"] == USER_A


def test_add_alias_is_case_insensitive():
    u = _user()
    _seed(USER_A)
    u.add_alias(USER_A, "Kiana")

    ok, message = u.add_alias(USER_A, "kiana")

    assert ok is False
    assert "已经记过" in message
    assert u.get_aliases(USER_A) == ["Kiana"]


def test_alias_limit_is_enforced():
    u = _user()
    _seed(USER_A)
    for i in range(u.ALIAS_LIMIT):
        assert u.add_alias(USER_A, f"别名{i}")[0] is True

    ok, message = u.add_alias(USER_A, "再来一个")

    assert ok is False
    assert "最多" in message


def test_remove_alias():
    u = _user()
    _seed(USER_A)
    u.add_alias(USER_A, "小A")

    ok, message = u.remove_alias(USER_A, "小a")

    assert ok is True
    assert "忘掉" in message
    assert u.get_aliases(USER_A) == []


def test_remove_unknown_alias_reports():
    u = _user()
    _seed(USER_A)

    ok, message = u.remove_alias(USER_A, "不存在")

    assert ok is False
    assert "没有记过" in message


def test_add_empty_alias_rejected():
    u = _user()
    _seed(USER_A)

    assert u.add_alias(USER_A, "   ")[0] is False


# ---------------------------------------------------------------- 找人


def test_find_user_by_id():
    u = _user()
    _seed(USER_A)

    assert u.find_user(USER_A)["user_id"] == USER_A


def test_find_user_by_partial_id():
    u = _user()
    _seed(USER_A)

    assert u.find_user(USER_A[-5:])["user_id"] == USER_A


def test_find_user_by_nickname(monkeypatch):
    u = _user()
    _seed(USER_A)
    monkeypatch.setattr(u, "_nickname", lambda uid: "小A" if uid == USER_A else "")

    assert u.find_user("小A")["user_id"] == USER_A


def test_find_user_by_profile_mention(monkeypatch):
    u = _user()
    _seed(USER_A, profile="养了两只猫的程序员")
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    assert u.find_user("程序员")["user_id"] == USER_A


def test_find_user_missing_returns_none(monkeypatch):
    u = _user()
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    assert u.find_user("查无此人") is None


def test_find_user_empty_query_returns_none():
    assert _user().find_user("  ") is None


def test_alias_lookup_beats_nickname(monkeypatch):
    """别名比昵称更贴近群里的叫法，先匹配别名。"""
    u = _user()
    _seed(USER_A)
    _seed(USER_B)
    u.add_alias(USER_B, "阿边")
    monkeypatch.setattr(u, "_nickname", lambda uid: "阿边" if uid == USER_A else "边")
    monkeypatch.setattr(
        u,
        "list_known_users",
        lambda limit=20: [
            {
                "user_id": USER_A,
                "nickname": "阿边",
                "alias": [],
                "familiarity": 1.0,
                "love": 0,
                "mood_tag": "",
                "profile": "",
                "relation": "",
                "is_master": False,
            },
            {
                "user_id": USER_B,
                "nickname": "边",
                "alias": ["阿边"],
                "familiarity": 0.0,
                "love": 0,
                "mood_tag": "",
                "profile": "",
                "relation": "",
                "is_master": False,
            },
        ],
    )

    assert u.find_user("阿边")["user_id"] == USER_B


# ------------------------------------------------------- 功能调用


def _call(func, **kwargs):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
    )

    data = FunctionCallingData(sender_id="", chat_id="", sender=None, data=dict(kwargs))
    return asyncio.run(FunctionCallingManager.call(func, data))


def test_get_user_info_reports_full_profile(monkeypatch):
    u = _user()
    _seed(
        USER_A,
        profile="养了两只猫的程序员",
        alias=["小A", "A酱"],
        love=200,
        familiarity=0.5,
    )
    monkeypatch.setattr(u, "_nickname", lambda uid: "阿边" if uid == USER_A else "")
    monkeypatch.setattr(u, "_is_master", lambda uid: uid == USER_A)

    text = _call("user", query="小A")

    assert f"QQ {USER_A}" in text
    assert "阿边" in text
    assert "小A" in text and "A酱" in text
    assert "主人" in text
    assert "好感度 200" in text
    assert "养了两只猫" in text


def test_get_user_info_unknown_person(monkeypatch):
    monkeypatch.setattr(_user(), "_nickname", lambda uid: "")

    text = _call("user", query="路人甲")

    assert "不太记得" in text


def test_get_user_info_requires_query():
    assert "才能查" in _call("user", query="")


def test_user_alias_adds_for_known_user(monkeypatch):
    u = _user()
    _seed(USER_A)
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    text = _call("alias", query=USER_A, alias="边边")

    assert "已记下" in text
    assert u.get_aliases(USER_A) == ["边边"]


def test_user_alias_adds_by_alias_name(monkeypatch):
    """用「已有的别名」也能定位到人，再挂新别名。"""
    u = _user()
    _seed(USER_A)
    u.add_alias(USER_A, "小A")
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    _call("alias", query="小A", alias="A酱")

    assert u.get_aliases(USER_A) == ["小A", "A酱"]


def test_user_alias_works_for_unknown_numeric_id():
    """还没聊过的人，只要报得出 QQ 号就能先记别名。"""
    u = _user()

    text = _call("alias", query=USER_C, alias="新朋友")

    assert "已记下" in text
    assert u.get_aliases(USER_C) == ["新朋友"]


def test_user_alias_remove(monkeypatch):
    u = _user()
    _seed(USER_A)
    u.add_alias(USER_A, "小A")
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    text = _call("alias", query=USER_A, alias="小A", opt="remove")

    assert "忘掉" in text
    assert u.get_aliases(USER_A) == []


def test_user_alias_rejects_unknown_name():
    text = _call("alias", query="查无此人", alias="x")

    assert "先确认是哪位" in text


def test_relation_query_matches_alias(monkeypatch):
    u = _user()
    _seed(USER_A)
    u.add_alias(USER_A, "小A")
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    text = _call("rel_get", name="小A")

    assert USER_A in text


def test_relation_query_lists_known_users(monkeypatch):
    u = _user()
    _seed(USER_A)
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    text = _call("rel_get", name="", list_all=True)

    assert "你认识的人" in text
    assert USER_A in text


def test_relation_query_refuses_blank_name(monkeypatch):
    """留空不再等于「列所有人」：要么给个名字，要么显式 list_all。"""
    u = _user()
    _seed(USER_A)
    monkeypatch.setattr(u, "_nickname", lambda uid: "")

    text = _call("rel_get", name="")

    assert "给一个参数" in text
    assert USER_A not in text
