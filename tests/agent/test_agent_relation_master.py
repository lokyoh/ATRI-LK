"""「你主人是谁」要有确定答案。

提示词里只带**当前对话人**的身份，主动开口时连对话人都没有。被问到主人是谁
时她原本只能去列「认识的人」，而那个列表只给关系描述（很熟 / 有好感），
**不带主人标记**——等于让她猜。

现在 `rel_get(master=true)` 直接给名单，依据是 `MASTER_LIST`
（和指令权限同一份），并且每次现取：`from ATRI.permission import MASTER_LIST`
拿到的是 import 时的快照，动态加的主人要重启才认。
"""

import asyncio

import pytest


def _user_mod():
    from ATRI.system.agent.agent import user

    return user


def _fc_mod():
    from ATRI.system.agent.agent import function_calling

    return function_calling


def _data(**args):
    return _fc_mod().FunctionCallingData("2000000001", "100000001", None, args, None)


def _rc():
    """功能调用类是在 register_function_calling() 里定义的，得先注册。"""
    fc = _fc_mod()
    if "rel_get" not in fc.FunctionCallingManager.function_calling:
        fc.register_function_calling()
    return fc.FunctionCallingManager.function_calling["rel_get"]


# ------------------------------------------------- 主人名单本身


def test_get_master_ids_is_sorted(monkeypatch):
    from ATRI import permission

    monkeypatch.setattr(permission, "_load_masters", lambda: {"9", "2", "10"})

    assert permission.get_master_ids() == ["10", "2", "9"]


def test_get_master_ids_is_empty_when_nobody(monkeypatch):
    from ATRI import permission

    monkeypatch.setattr(permission, "_load_masters", lambda: set())

    assert permission.get_master_ids() == []


# ------------------------------------------------- 渲染「主人是谁」


def test_describe_masters_without_any(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: [])

    assert "没有登记主人" in m.describe_masters()


def test_describe_masters_with_record(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(
        m,
        "find_user",
        lambda q: {
            "user_id": "2000000001",
            "nickname": "测试用户",
            "alias": ["小默"],
            "profile": "喜欢安静",
            "relation": "很熟；你对这个人有好感",
            "love": 500,
            "familiarity": 0.8,
            "is_master": True,
        },
    )

    text = m.describe_masters()

    assert "主人：2000000001（测试用户）" in text
    assert "别名：小默" in text
    assert "你对TA的印象：喜欢安静" in text
    assert "你和TA的关系：很熟" in text


def test_describe_masters_without_record(monkeypatch):
    """还没跟她说过话的主人：只说号码，不编名字。"""
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(m, "find_user", lambda q: None)
    monkeypatch.setattr(m, "_nickname", lambda uid: "")

    text = m.describe_masters()

    assert text.splitlines()[0] == "主人：2000000001"
    assert "只知道号码" in text


def test_describe_masters_with_several(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["1", "2"])
    monkeypatch.setattr(m, "find_user", lambda q: None)
    monkeypatch.setattr(m, "_nickname", lambda uid: "")

    text = m.describe_masters()

    assert "你的主人有 2 位" in text
    assert "主人：1" in text and "主人：2" in text


# ------------------------------------------------- 功能调用入口


def test_rel_get_master_true(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(m, "find_user", lambda q: None)
    monkeypatch.setattr(m, "_nickname", lambda uid: "")

    out = asyncio.run(_rc().call(_data(master=True)))

    assert "主人：2000000001" in out


@pytest.mark.parametrize("raw", ["true", "True", "1", "yes", "是"])
def test_rel_get_master_from_string(monkeypatch, raw):
    """模型输出的是文本，参数可能以字符串形式到达。"""
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(m, "find_user", lambda q: None)
    monkeypatch.setattr(m, "_nickname", lambda uid: "")

    out = asyncio.run(_rc().call(_data(master=raw)))

    assert "主人：2000000001" in out


def test_rel_get_master_false_falls_through(monkeypatch):
    """master=false 时不能误走主人查询，仍按 name 的规则处理。"""
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(m, "list_known_users", lambda *a, **k: [])

    out = asyncio.run(_rc().call(_data(master="false")))

    assert "给一个参数" in out


def test_rel_get_list_all_is_explicit(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: [])
    monkeypatch.setattr(
        m,
        "list_known_users",
        lambda *a, **k: [
            {
                "user_id": "2000000001",
                "nickname": "测试用户",
                "alias": [],
                "relation": "很熟",
                "love": 100,
                "familiarity": 0.9,
                "profile": "",
                "is_master": False,
            }
        ],
    )

    out = asyncio.run(_rc().call(_data(list_all=True)))

    assert "你认识的人" in out and "2000000001" in out


def test_rel_get_answers_every_given_param(monkeypatch):
    """给几个参数就返回几份结果，不要求三选一。"""
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: [])
    monkeypatch.setattr(
        m,
        "find_user",
        lambda q: {
            "user_id": "2000000001",
            "nickname": "测试用户",
            "alias": [],
            "profile": "",
            "relation": "很熟",
            "love": 100,
            "familiarity": 0.9,
            "is_master": False,
        },
    )
    monkeypatch.setattr(
        m,
        "list_known_users",
        lambda *a, **k: [
            {
                "user_id": "2000000001",
                "nickname": "测试用户",
                "alias": [],
                "relation": "很熟",
                "love": 100,
                "familiarity": 0.9,
                "profile": "",
                "is_master": False,
            }
        ],
    )

    out = asyncio.run(_rc().call(_data(name="测试用户", list_all=True)))

    assert "很熟" in out
    assert "你认识的人" in out


def test_rel_get_forbids_blank_name(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: [])
    monkeypatch.setattr(m, "list_known_users", lambda *a, **k: [])

    out = asyncio.run(_rc().call(_data(name="   ")))

    assert "给一个参数" in out
    assert "还没记住任何人" not in out


def test_rel_get_declares_list_all():
    args = {a.name: a for a in _rc().args}

    assert args["list_all"].type == "bool"
    for key in ("name", "master", "list_all"):
        assert "可选" in args[key].description
        assert "必填" not in args[key].description
    assert "10" in args["list_all"].description


def test_rel_get_master_arg_declared():
    args = {a.name: a for a in _rc().args}

    assert args["master"].type == "bool"


def test_rel_get_normal_path_untouched(monkeypatch):
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: [])
    monkeypatch.setattr(
        m,
        "find_user",
        lambda q: {
            "user_id": "2000000001",
            "nickname": "测试用户",
            "alias": [],
            "profile": "",
            "relation": "很熟",
            "love": 100,
            "familiarity": 0.5,
            "is_master": False,
        },
    )

    out = asyncio.run(_rc().call(_data(name="测试用户")))

    assert "2000000001" in out and "很熟" in out


# --------------------------------------- 「这是你主人」也要现取名单


def test_get_user_group_uses_live_master_list(monkeypatch):
    from ATRI.system.agent.agent import util

    monkeypatch.setattr(util, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(util.user_manager, "resolve_user_id", lambda x: str(x))

    assert util.get_user_group("2000000001") == "主人"
    assert util.get_user_group("999") == "用户"


def test_rel_get_master_and_name_both_returned(monkeypatch):
    """master 和 name 同时给：两件事都答，而不是只挑一个。"""
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(m, "_nickname", lambda uid: "")
    monkeypatch.setattr(
        m,
        "find_user",
        lambda q: {
            "user_id": "2000000001",
            "nickname": "测试用户",
            "alias": [],
            "profile": "",
            "relation": "很熟",
            "love": 100,
            "familiarity": 0.9,
            "is_master": True,
        },
    )

    out = asyncio.run(_rc().call(_data(master=True, name="测试用户")))

    assert "主人：2000000001" in out
    assert "很熟" in out


def test_known_users_limit_is_ten():
    """名单上限 10：再长的名单没人读完，只是白烧 token。"""
    m = _user_mod()

    assert m.KNOWN_USERS_LIMIT == 10


def test_rel_get_all_three_given(monkeypatch):
    """三个都给：三段结果按 name → master → list_all 排。"""
    m = _user_mod()
    monkeypatch.setattr(m, "get_master_ids", lambda: ["2000000001"])
    monkeypatch.setattr(m, "_nickname", lambda uid: "")
    monkeypatch.setattr(
        m,
        "find_user",
        lambda q: {
            "user_id": "2000000001",
            "nickname": "测试用户",
            "alias": [],
            "profile": "喜欢安静",
            "relation": "很熟",
            "love": 100,
            "familiarity": 0.9,
            "is_master": True,
        },
    )
    monkeypatch.setattr(
        m,
        "list_known_users",
        lambda *a, **k: [
            {
                "user_id": "2000000001",
                "nickname": "测试用户",
                "alias": [],
                "relation": "很熟",
            }
        ],
    )

    out = asyncio.run(_rc().call(_data(name="测试用户", master=True, list_all=True)))

    assert "喜欢安静" in out
    assert "主人：2000000001" in out
    assert "你认识的人" in out
    assert "- 2000000001（测试用户）" in out
