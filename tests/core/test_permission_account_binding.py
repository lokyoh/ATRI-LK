"""主人的判定要跟着 lkbot 的账号绑定走。

一个人可能有多个账号：主账号登记在 ``master.json``，其他账号通过
``/获取绑定密钥`` + ``/绑定已有账号`` 关联到它。

**换号不该丢权限**。所以判定分两步：先看原值在不在名单里，不在就把账号
解析到主账号再判。只认原始 ID 的话，他换个号就什么权限都没了。
"""

import pytest


def _perm():
    from ATRI import permission

    return permission


@pytest.fixture
def masters(monkeypatch):
    """把主人名单固定成 {'main-1'}，绑定关系固定成 {'sub-1': 'main-1'}。"""
    perm = _perm()
    monkeypatch.setattr(perm, "_load_masters", lambda: {"main-1"})
    monkeypatch.setattr(
        perm,
        "resolve_account_id",
        lambda uid: {"sub-1": "main-1"}.get(str(uid), str(uid)),
    )
    return perm


# ------------------------------------------------- 账号 -> 是否主人


def test_main_account_is_master(masters):
    assert masters.is_master_user("main-1") is True


def test_bound_sub_account_is_master(masters):
    """核心：绑定了的小号也算主人。"""
    assert masters.is_master_user("sub-1") is True


def test_stranger_is_not_master(masters):
    assert masters.is_master_user("stranger") is False


@pytest.mark.parametrize("blank", ["", None])
def test_blank_is_not_master(masters, blank):
    assert masters.is_master_user(blank) is False


def test_int_id_is_accepted(masters):
    """上游可能传 int，判定不该因此出错。"""
    assert masters.is_master_user(123) is False


# ------------------------------------------------- 事件 -> 是否主人


class _Event:
    def __init__(self, user_id):
        self._user_id = user_id

    def get_user_id(self):
        return self._user_id


def test_event_of_sub_account_is_master(masters):
    assert masters.is_master(None, _Event("sub-1")) is True


def test_event_of_stranger_is_not_master(masters):
    assert masters.is_master(None, _Event("stranger")) is False


def test_broken_event_is_not_master(masters):
    class Broken:
        def get_user_id(self):
            raise RuntimeError("boom")

    assert masters.is_master(None, Broken()) is False


# ------------------------------------------------- 容错


def test_resolution_failure_falls_back_to_raw(monkeypatch):
    """用户系统坏了也不能让权限判定整体失效——退回原值。"""
    perm = _perm()

    class Boom:
        def resolve_user_id(self, uid):
            raise RuntimeError("db down")

    monkeypatch.setattr(
        "ATRI.system.lkapi.entity.user.user_manager", Boom(), raising=False
    )

    assert perm.resolve_account_id("main-1") == "main-1"


def test_resolution_without_user_system(monkeypatch):
    """没有 lkbot 用户系统时同样退回原值，不抛。"""
    perm = _perm()
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if "lkapi" in name:
            raise ImportError("no lkapi")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    assert perm.resolve_account_id("abc") == "abc"


def test_main_account_short_circuits(masters, monkeypatch):
    """原值命中时不该再去解析（少一次查询，也避免解析出错）。"""
    called = []
    monkeypatch.setattr(
        masters, "resolve_account_id", lambda uid: called.append(uid) or str(uid)
    )

    assert masters.is_master_user("main-1") is True
    assert called == []


def test_sub_account_triggers_resolution(masters, monkeypatch):
    called = []
    monkeypatch.setattr(
        masters, "resolve_account_id", lambda uid: called.append(uid) or "main-1"
    )

    assert masters.is_master_user("sub-1") is True
    assert called == ["sub-1"]


# --------------------------------------- 导入期不该拉起用户系统


def test_permission_has_no_toplevel_user_import():
    """permission 是最底层模块，顶层 import lkapi 会形成循环。"""
    import inspect

    source = inspect.getsource(_perm())

    assert "from ATRI.system.lkapi" not in source.split("def resolve_account_id")[0], (
        "顶层不能 import lkapi，必须延迟到函数内"
    )


# --------------------------------------- 各处判定都要走绑定


def test_lkbot_util_uses_live_list(monkeypatch):
    """她认主人的那条路不能再拿 import 快照。

    注意 patch 的是 util 模块里的名字：`from ... import get_master_ids`
    是直接绑定，patch permission 上的同名属性影响不到它。
    """
    from ATRI.system.lkbot import util as lk_util

    monkeypatch.setattr(lk_util, "get_master_ids", lambda: ["main-1"])

    assert lk_util.BaseFunc.is_master("main-1") is True
    assert lk_util.BaseFunc.is_master("stranger") is False


def test_no_module_keeps_the_snapshot():
    """全仓不该再有别处用 import 时的 MASTER_LIST 判人。"""
    import pathlib

    root = pathlib.Path("ATRI")
    offenders = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        # 只看「拿它判人」的用法，不看注释与转出
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"""'):
                continue
            if "in MASTER_LIST" in stripped:
                offenders.append(f"{path}: {stripped}")

    assert offenders == [], f"这些地方还在用 import 快照判人：{offenders}"
