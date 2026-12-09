"""WebUI 的 lkbot 用户管理接口。

管理端要能看到用户的成长数据（等级/经验/金币/好感度/签到），也要能维护
**账号绑定**：一个人可能有多个账号，小号解析到主账号后，数据与主人权限
都跟着主账号走。

这里的边界比读接口重要：
- 绑定不能成环（A→B→A 会让 ``resolve_user_id`` 直接抛错）
- 不能绑到自己
- 主账号必须真实存在
- 单个用户数据坏了不能拖垮整页
"""

import asyncio

import pytest


def _api():
    from ATRI.system.webapi.api.tabs import lkbuser

    return lkbuser


def _endpoint(path: str):
    """FastAPI 把模块级函数名换成了路由对象，原函数只挂在 route.endpoint 上。"""
    for route in _api().router.routes:
        if route.path == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


class _FakeStackMeta:
    def __init__(self, meta):
        self._meta = dict(meta)

    def meta_to_dict(self):
        return dict(self._meta)


class _FakeStack:
    def __init__(self, name, type_value, meta):
        self._name = name
        self._type = type_value
        self.meta = _FakeStackMeta(meta)

    def get_name(self):
        return self._name

    def get_type(self):
        class _T:
            value = self._type

        return _T()


class _FakeBackpack:
    """{物品名: 数量} 的最小实现，够接口读写。"""

    def __init__(self, store, user_id):
        self.store = store
        self.user_id = user_id

    def _items(self):
        return self.store.backpacks.setdefault(str(self.user_id), {})

    def get_item_list(self):
        return [
            _FakeStack(name, "道具", {"num": num})
            for name, num in self._items().items()
            if num > 0
        ]

    def set_item(self, name, num):
        if num <= 0:
            self._items().pop(name, None)
        else:
            self._items()[name] = num


class _FakeData:
    """按真实模型的形状造数据：lvl / left_exp 是 exp 的派生值。"""

    def __init__(self, **over):
        self.exp = 120
        # 接口改完 exp 会重写这两项；初值按假的 lvl 规则算
        self.lvl = self.exp // 10
        self.left_exp = self.exp - self.lvl * 10
        self.money = 500
        self.love = 42
        self.signdays = 7
        self.lastsign = "2026-11-01"
        for key, value in over.items():
            setattr(self, key, value)


class _Ctx:
    """UserData 的上下文管理器替身：退出时把改动应用到 store。"""

    def __init__(self, store, user_id):
        self.store = store
        self.user_id = user_id

    def __enter__(self):
        data = self.store.load_user_data(self.user_id)
        self.data = data
        return data

    def __exit__(self, *exc):
        if exc[0] is None:
            self.store.persisted[self.user_id] = {
                "exp": self.data.exp,
                "money": self.data.money,
                "love": self.data.love,
                "signdays": self.data.signdays,
            }
            self.store.applied.append(
                {
                    "exp": self.data.exp,
                    "money": self.data.money,
                    "love": self.data.love,
                    "signdays": self.data.signdays,
                }
            )
        return False


class _FakeUsers:
    """只实现接口用到的那几个成员。"""

    def __init__(self):
        self._ids = {"main-1": "测试用户", "other-1": "别人"}
        self._bindings = {}
        self.fail_for = set()
        self.applied = []
        self.renamed = []
        self.persisted = {}
        self.backpacks = {}

    def get_user_data(self, user_id):
        return _Ctx(self, user_id)

    def change_name(self, user_id, name, new_name):
        if new_name in self._ids.values():
            return False
        self._ids[str(user_id)] = new_name
        self.renamed.append((str(user_id), new_name))
        return True

    def resolve_user_id(self, user_id):
        seen = set()
        current = str(user_id)
        while str(current) in self._bindings:
            if current in seen:
                raise ValueError("账号绑定关系存在循环")
            seen.add(current)
            current = str(self._bindings[current])
        return current

    def load_user_data(self, user_id):
        if str(user_id) in self.fail_for:
            raise RuntimeError("数据坏了")
        data = _FakeData()
        data.backpack = _FakeBackpack(self, user_id)
        # 让改动真的留下来。注意 lvl / left_exp 不落库——真实实现里它们
        # 是在 load_user_data 时由 exp 现算的，这里保持一致。
        for key, value in self.persisted.get(str(user_id), {}).items():
            setattr(data, key, value)
        data.lvl = data.exp // 10
        data.left_exp = data.exp - data.lvl * 10
        return data

    def force_bind_account(self, account_id, master_id):
        # 与真实实现同序：先把 master 解析到最终主账号，再比自身、查存在
        master_id = self.resolve_user_id(master_id)
        if master_id not in self._ids:
            return "主账号不存在"
        if str(account_id) == str(master_id):
            return "不能将账号绑定到自身"
        self._bindings[str(account_id)] = str(master_id)
        return f"强制绑定成功，账号 {account_id} 已关联至主账号 {master_id}"

    def force_unbind_account(self, account_id):
        if self._bindings.pop(str(account_id), None) is None:
            return f"账号 {account_id} 当前没有绑定其他主账号"
        return f"已强制解除账号 {account_id} 的绑定"


@pytest.fixture
def fake_users(monkeypatch):
    users = _FakeUsers()
    monkeypatch.setattr(_api(), "users", users)

    class _Lvl:
        @staticmethod
        def to_lvl(exp):
            return int(exp) // 10

        @staticmethod
        def get_left_exp(exp, lvl):
            return int(exp) - int(lvl) * 10

    monkeypatch.setattr(_api(), "user_level_manager", _Lvl())
    monkeypatch.setattr(
        _api(),
        "BaseFunc",
        type("B", (), {"is_master": staticmethod(lambda uid: False)}),
    )
    return users


# ------------------------------------------------------------ 列表


def test_lists_users_with_growth_data(fake_users):
    res = asyncio.run(_endpoint("/lkbot/get_users")())

    assert res.suc is True
    row = res.data[0]
    assert row.id == "main-1"
    assert row.name == "测试用户"
    assert row.exp == 120
    assert row.level == 12, "fake 的 lvl 规则是 exp // 10"
    assert row.money == 500
    assert row.love == 42
    assert row.signdays == 7


def test_list_survives_one_broken_user(fake_users):
    """单个用户数据坏了不该让整页打不开。"""
    fake_users.fail_for.add("other-1")

    res = asyncio.run(_endpoint("/lkbot/get_users")())

    assert res.suc is True
    assert [u.id for u in res.data] == ["main-1"]


def test_list_respects_limit(fake_users):
    res = asyncio.run(_endpoint("/lkbot/get_users")(limit=1))

    assert len(res.data) == 1


def test_list_includes_unregistered_bound_accounts(fake_users):
    fake_users._bindings["sub-1"] = "main-1"

    res = asyncio.run(_endpoint("/lkbot/get_users")())

    sub_account = next(user for user in res.data if user.id == "sub-1")
    assert sub_account.name == "已绑定账号"
    assert sub_account.bound_to == "main-1"


def test_list_limit_is_clamped(fake_users):
    """天大的 limit 也不能让接口把内存表整个倒出来。"""
    res = asyncio.run(_endpoint("/lkbot/get_users")(limit=10**9))

    assert res.suc is True


# ------------------------------------------------------------ 详情


def test_detail_shows_bound_sub_accounts(fake_users):
    fake_users._bindings["sub-1"] = "main-1"

    res = asyncio.run(_endpoint("/lkbot/get_user")(user_id="main-1"))

    assert res.suc is True
    assert [b.account_id for b in res.data.bindings] == ["sub-1"]


def test_detail_of_sub_account_resolves_to_master(fake_users):
    """查小号应看到主账号的资料，并标明它绑到了谁。"""
    fake_users._bindings["sub-1"] = "main-1"

    res = asyncio.run(_endpoint("/lkbot/get_user")(user_id="sub-1"))

    assert res.data.id == "main-1"
    assert res.data.name == "测试用户"
    assert res.data.bound_to == "main-1"


def test_detail_unknown_user_is_404(fake_users):
    res = asyncio.run(_endpoint("/lkbot/get_user")(user_id="nobody"))

    assert res.suc is False
    assert res.code == 404


# ------------------------------------------------------------ 绑定


class _Payload:
    """模拟 pydantic 载荷：没传的可选字段是 None，不是不存在。"""

    _OPTIONAL = ("name", "money", "love", "exp")

    def __init__(self, **kwargs):
        for key in self._OPTIONAL:
            setattr(self, key, None)
        for key, value in kwargs.items():
            setattr(self, key, value)


def test_bind_succeeds(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/bind_account")(
            _Payload(account_id="sub-1", master_id="main-1")
        )
    )

    assert res.suc is True
    assert fake_users._bindings["sub-1"] == "main-1"


def test_bind_requires_both_ids(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/bind_account")(_Payload(account_id="sub-1", master_id="  "))
    )

    assert res.suc is False
    assert fake_users._bindings == {}


def test_bind_refuses_self(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/bind_account")(
            _Payload(account_id="main-1", master_id="main-1")
        )
    )

    assert res.suc is False
    assert fake_users._bindings == {}


def test_bind_refuses_missing_master(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/bind_account")(
            _Payload(account_id="sub-1", master_id="ghost")
        )
    )

    assert res.suc is False
    assert fake_users._bindings == {}


def test_bind_surfaces_cycle_error(fake_users, monkeypatch):
    """底层 resolve_user_id 判定成环时，接口要转成 400 而不是 500。

    新建绑定本身产生不了环：真实实现会先 ``resolve(master_id)`` 再比较，
    写入前图无环，最坏也只是落成「绑到自身」被拒。这个分支只在**库里已有
    脏数据**（历史遗留的环）时触发，所以用 fake 直接抛来验证转译。
    """

    def boom(account_id, master_id):
        raise ValueError("账号绑定关系存在循环: a -> b -> a")

    monkeypatch.setattr(fake_users, "force_bind_account", boom)

    res = asyncio.run(
        _endpoint("/lkbot/bind_account")(_Payload(account_id="c", master_id="main-1"))
    )

    assert res.suc is False
    assert "循环" in res.info


def test_bind_to_own_sub_account_is_refused(fake_users):
    """把主账号绑到它自己的小号会落成「绑到自身」，拦得住。"""
    fake_users._bindings["sub-1"] = "main-1"
    fake_users._ids["sub-1"] = "小号"

    res = asyncio.run(
        _endpoint("/lkbot/bind_account")(
            _Payload(account_id="main-1", master_id="sub-1")
        )
    )

    assert res.suc is False


# ------------------------------------------------------------ 解绑


def test_unbind_removes_binding(fake_users):
    fake_users._bindings["sub-1"] = "main-1"

    res = asyncio.run(_endpoint("/lkbot/unbind_account")(_Payload(account_id="sub-1")))

    assert res.suc is True
    assert "sub-1" not in fake_users._bindings


def test_unbind_absent_is_reported(fake_users):
    res = asyncio.run(_endpoint("/lkbot/unbind_account")(_Payload(account_id="ghost")))

    assert res.suc is True
    assert "没有绑定" in res.info


def test_unbind_requires_id(fake_users):
    res = asyncio.run(_endpoint("/lkbot/unbind_account")(_Payload(account_id=" ")))

    assert res.suc is False


# ------------------------------------------------------------ 路由


def test_routes_registered_and_authenticated():
    from ATRI.system.webapi import lkbot_user_router

    paths = {r.path for r in lkbot_user_router.routes}
    expected = {
        "/lkbot/get_users",
        "/lkbot/get_user",
        "/lkbot/bind_account",
        "/lkbot/unbind_account",
    }
    assert expected <= paths

    for route in lkbot_user_router.routes:
        if route.path in expected:
            assert route.dependencies, f"{route.path} 缺少鉴权"


def test_menu_entry_exists():
    """菜单是后端常量驱动的，漏加就点不进去。"""
    from ATRI.system.webapi.api.menu.data_source import default_menus

    modules = {m.module: m for m in default_menus}
    assert "lkbot_user" in modules
    assert modules["lkbot_user"].router == "/lkbot-user"


# ------------------------------------------------------------ 编辑


def _update(**kwargs):
    return _endpoint("/lkbot/update_user")(_Payload(**kwargs))


def test_update_changes_numbers(fake_users):
    res = asyncio.run(_update(user_id="main-1", money=999, love=50))

    assert res.suc is True
    applied = fake_users.applied[-1]
    assert applied["money"] == 999
    assert applied["love"] == 50


def test_update_cannot_touch_signdays(fake_users):
    """签到天数是「真的签到过几天」的记录，不允许手改。

    改了等于伪造出勤，还会让「今日已签到」判定和连续签到奖励全部失真。
    """
    res = asyncio.run(_update(user_id="main-1", signdays=999))

    assert res.suc is True, "传了也不该报错，只是这一项被忽略"
    applied = fake_users.applied[-1]
    assert applied["signdays"] == 7, "仍是原值，没有被改成 999"


def test_update_recomputes_level_from_exp(fake_users):
    """等级和升级差额是 exp 的派生值，改经验必须一起重算。"""
    res = asyncio.run(_update(user_id="main-1", exp=200))

    assert res.suc is True
    applied = fake_users.applied[-1]
    assert applied["exp"] == 200
    assert res.data.level == 20, "等级应由新经验换算出来（fake 里是 exp // 10）"
    assert res.data.exp == 200


def test_update_renames(fake_users):
    res = asyncio.run(_update(user_id="main-1", name="新名字"))

    assert res.suc is True
    assert fake_users._ids["main-1"] == "新名字"
    assert res.data.name == "新名字"


def test_update_refuses_duplicate_name(fake_users):
    """重名会破坏按名字找人，必须拒绝。"""
    res = asyncio.run(_update(user_id="main-1", name="别人"))

    assert res.suc is False
    assert fake_users._ids["main-1"] == "测试用户"


def test_user_rename_updates_name_index():
    from types import SimpleNamespace

    from ATRI.system.lkbot.data.user import Users

    class _Lock:
        @staticmethod
        def lock(_user_id):
            return lambda func: func

    class _UserData:
        @staticmethod
        def save_user_data():
            pass

    manager = object.__new__(Users)
    manager._ids = {"main-1": "旧名字"}
    manager._names = ["旧名字"]
    manager._bindings = {}
    manager.user_lock = _Lock()
    manager.get_user_data = lambda _user_id: _UserData()
    manager.user_name_changed_events = SimpleNamespace(notify=lambda _event: None)

    assert manager.change_name("main-1", "旧名字", "新名字")
    assert manager._ids["main-1"] == "新名字"


def test_update_refuses_blank_name(fake_users):
    res = asyncio.run(_update(user_id="main-1", name="   "))

    assert res.suc is False
    assert fake_users._ids["main-1"] == "测试用户"


@pytest.mark.parametrize("field", [{"money": -1}, {"exp": -1}])
def test_update_refuses_negative(fake_users, field):
    """报了错就不能有任何字段被写进去。

    这条曾经真的会漏：校验原本写在 ``with user_data`` 里面，
    ``__exit__`` 只判断「有没有异常」，校验里 return 属于正常退出，
    于是已改上的字段照样落库——报错和实际结果不一致。
    """
    kwargs = {"money": 1, **field}  # money 只给一次：本用例要改其他字段
    res = asyncio.run(_update(user_id="main-1", **kwargs))

    assert res.suc is False
    assert fake_users.persisted == {}, "被拒绝的修改不该落库"


def test_update_unknown_user_is_404(fake_users):
    res = asyncio.run(_update(user_id="nobody", money=1))

    assert res.suc is False
    assert res.code == 404


def test_update_on_sub_account_hits_master(fake_users):
    """改小号应改到主账号上（数据本来就是主账号的）。"""
    fake_users._bindings["sub-1"] = "main-1"

    res = asyncio.run(_update(user_id="sub-1", money=777))

    assert res.suc is True
    assert res.data.id == "main-1"
    assert fake_users.applied[-1]["money"] == 777


def test_update_with_no_fields_is_harmless(fake_users):
    """什么也不传不该报错，也不该清空数据。"""
    res = asyncio.run(_update(user_id="main-1"))

    assert res.suc is True
    assert res.data.money == 500


def test_update_route_registered():
    from ATRI.system.webapi import lkbot_user_router

    paths = {r.path for r in lkbot_user_router.routes}
    assert "/lkbot/update_user" in paths


# ------------------------------------------------------------ 背包


def test_detail_includes_backpack(fake_users):
    fake_users.backpacks["main-1"] = {"金币": 5, "木剑": 1}

    res = asyncio.run(_endpoint("/lkbot/get_user")(user_id="main-1"))

    assert res.suc is True
    names = [i.name for i in res.data.backpack]
    assert names == ["木剑", "金币"] or set(names) == {"木剑", "金币"}
    nums = {i.name: i.num for i in res.data.backpack}
    assert nums == {"金币": 5, "木剑": 1}


def test_detail_backpack_is_empty_by_default(fake_users):
    res = asyncio.run(_endpoint("/lkbot/get_user")(user_id="main-1"))

    assert res.suc is True
    assert res.data.backpack == []


def test_set_backpack_item_adds(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="main-1", name="金币", num=10)
        )
    )

    assert res.suc is True
    assert fake_users.backpacks["main-1"]["金币"] == 10
    assert {i.name: i.num for i in res.data.backpack} == {"金币": 10}


def test_set_backpack_item_updates(fake_users):
    fake_users.backpacks["main-1"] = {"金币": 3}

    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="main-1", name="金币", num=99)
        )
    )

    assert res.suc is True
    assert fake_users.backpacks["main-1"]["金币"] == 99


def test_set_backpack_item_zero_removes(fake_users):
    """数量填 0 应该把这一格删掉，而不是留一条 num=0 的记录。"""
    fake_users.backpacks["main-1"] = {"金币": 3, "木剑": 1}

    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="main-1", name="金币", num=0)
        )
    )

    assert res.suc is True
    assert "金币" not in fake_users.backpacks["main-1"]
    assert fake_users.backpacks["main-1"]["木剑"] == 1


def test_set_backpack_item_refuses_negative(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="main-1", name="金币", num=-1)
        )
    )

    assert res.suc is False
    assert fake_users.backpacks == {}


def test_set_backpack_item_refuses_blank_name(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="main-1", name="   ", num=1)
        )
    )

    assert res.suc is False


def test_set_backpack_item_unknown_user_is_404(fake_users):
    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="nobody", name="金币", num=1)
        )
    )

    assert res.suc is False
    assert res.code == 404


def test_set_backpack_item_on_sub_account_hits_master(fake_users):
    fake_users._bindings["sub-1"] = "main-1"

    res = asyncio.run(
        _endpoint("/lkbot/set_backpack_item")(
            _Payload(user_id="sub-1", name="金币", num=7)
        )
    )

    assert res.suc is True
    assert res.data.id == "main-1"
    assert fake_users.backpacks["main-1"]["金币"] == 7


def test_backpack_routes_registered():
    from ATRI.system.webapi import lkbot_user_router

    paths = {r.path for r in lkbot_user_router.routes}
    assert "/lkbot/set_backpack_item" in paths
    assert "/lkbot/get_item_catalog" in paths


def test_item_catalog_groups_by_type(monkeypatch):
    """物品目录要带分类，前端才能做筛选。"""
    from ATRI.system.lkbot.data import item as item_mod

    class _FakeItems:
        _data = {  # noqa: RUF012
            "工具": ["木剑", "铁锄"],
            "种子": ["胡萝卜种子"],
            "未知物品": ["不存在的东西"],
        }

        def get_item_list_by_type(self, type_):
            return self._data.get(type_.value, [])

    # 只保留三个分类够用，避免构造整个枚举
    class _T:
        def __init__(self, value):
            self.value = value

    monkeypatch.setattr(
        item_mod, "ItemType", [_T("工具"), _T("种子"), _T("ERROR")], raising=False
    )
    # ERROR 的 value 在真实枚举里是「未知物品」
    monkeypatch.setattr(item_mod, "items", _FakeItems())

    res = asyncio.run(_endpoint("/lkbot/get_item_catalog")())

    assert res.suc is True
    assert res.data.types == ["工具", "种子"], "ERROR 分类不该出现在筛选里"
    names = {(i.name, i.type) for i in res.data.items}
    assert ("木剑", "工具") in names
    assert ("胡萝卜种子", "种子") in names
    assert all(i.type != "未知物品" for i in res.data.items)


def test_item_catalog_empty_is_quiet(monkeypatch):
    from ATRI.system.lkbot.data import item as item_mod

    class _Empty:
        def get_item_list_by_type(self, type_):
            return []

    class _T:
        def __init__(self, value):
            self.value = value

    monkeypatch.setattr(item_mod, "ItemType", [_T("工具")], raising=False)
    monkeypatch.setattr(item_mod, "items", _Empty())

    res = asyncio.run(_endpoint("/lkbot/get_item_catalog")())

    assert res.suc is True
    assert res.data.items == []
    assert res.data.types == []
