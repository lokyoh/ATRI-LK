"""服务类型标签页的动态性回归。

回归的问题：WebUI 的类型标签页与数量统计都写死了 8 个类型——
后端 ``PluginCount`` 把字段固定成 ``system`` / ``lkplugin`` / ... ，
前端 ``PluginManagePage.vue`` 又写死一份同名常量数组。于是往
``Service.ServiceType`` 里新增类型时，WebUI 完全看不到它。

现在两端都从 ``Service.ServiceType`` 派生：``ServiceType.key`` 是枚举名小写，
``/plugin/get_plugin_types`` 返回类型元信息，``/plugin/get_plugin_count`` 返回
以 key 为键的数量字典。
"""

import asyncio
import enum
import json

import pytest


def _service_type_enum():
    from ATRI.service import Service

    return Service.ServiceType


def _data_source():
    from ATRI.system.webapi.api.tabs.plugin_manage.data_source import ApiDataSource

    return ApiDataSource


def test_every_service_type_has_stable_key():
    """每个枚举成员都有小写枚举名作为稳定键，且不含 CLOSED 的冲突。"""
    service_type = _service_type_enum()
    keys = [t.key for t in service_type]

    assert keys == [t.name.lower() for t in service_type]
    assert len(keys) == len(set(keys)), "key 必须唯一"


def test_plugin_types_cover_all_enum_members_except_closed():
    """类型列表来自枚举本身，不是硬编码清单。"""
    from ATRI.service import Service

    result = asyncio.run(_data_source().get_plugin_types())
    expected = [t for t in Service.ServiceType if t != Service.ServiceType.CLOSED]

    assert [t.key for t in result.root] == [t.key for t in expected]
    assert [t.value for t in result.root] == [t.value for t in expected]


def test_plugin_count_keys_match_type_keys():
    """数量字典的键与类型列表的 key 一一对应。"""
    from ATRI.service import Service

    ds = _data_source()

    types = asyncio.run(ds.get_plugin_types()).root
    counts = asyncio.run(ds.get_plugin_count()).root

    expected = {t.key for t in Service.ServiceType if t != Service.ServiceType.CLOSED}
    assert set(counts) == {t.key for t in types}
    assert set(counts) == expected


def test_new_service_type_appears_automatically(monkeypatch):
    """模拟新增枚举成员：类型列表与数量字典都要自动带上新键。"""
    from ATRI.service import Service

    class SimulatedType(enum.Enum):
        @property
        def key(self) -> str:
            return self.name.lower()

    simulated = SimulatedType(
        "ServiceType",
        {**{m.name: m.value for m in Service.ServiceType}, "NEWTYPE": "新服务类型"},
    )
    monkeypatch.setattr(Service, "ServiceType", simulated)

    ds = _data_source()
    types = asyncio.run(ds.get_plugin_types()).root
    counts = asyncio.run(ds.get_plugin_count()).root

    assert any(t.key == "newtype" for t in types)
    assert any(t.value == "新服务类型" for t in types)
    assert "newtype" in counts
    assert counts["newtype"] == 0


def test_count_serializes_as_flat_dict():
    """``PluginCount`` 是 RootModel：JSON 里应是扁平字典而不是嵌套字段。"""
    from ATRI.system.webapi.base_model import Result

    result = Result.ok(asyncio.run(_data_source().get_plugin_count()), "ok")
    dumped = result.model_dump()

    assert isinstance(dumped["data"], dict)
    assert all(isinstance(v, int) for v in dumped["data"].values())
    # 确保能真正序列化（RootModel 容易在这里出问题）
    assert json.loads(json.dumps(dumped, ensure_ascii=False))


def test_routes_registered():
    """/plugin/get_plugin_types 与 get_plugin_count 都已挂到路由上。"""
    from ATRI.system.webapi.api.tabs.plugin_manage import router

    paths = {getattr(route, "path", "") for route in router.routes}

    assert "/plugin/get_plugin_types" in paths
    assert "/plugin/get_plugin_count" in paths


def test_typed_service_dict_tolerates_unknown_type(monkeypatch):
    """服务类型值不在枚举里时，统计不应整体 KeyError。"""
    from ATRI.service import ServiceInfo, ServiceTools

    class FakeService:
        def get_info(self):
            return ServiceInfo(
                service="脏数据服务",
                docs="",
                version="0",
                type="不存在的类型",
                author=None,
                permission=None,
                cmd_list=None,
                allow_switch=True,
            )

    monkeypatch.setattr(
        ServiceTools,
        "service_list",
        {"脏数据服务": FakeService()},
        raising=False,
    )

    result = ServiceTools.get_typed_service_dict()

    assert result["不存在的类型"] == ["脏数据服务"]


@pytest.mark.parametrize("member", ["SYSTEM", "HIDDEN", "OTHER"])
def test_key_is_enum_name_lowercased(member):
    service_type = _service_type_enum()

    assert getattr(service_type, member).key == member.lower()


def test_register_adds_member_in_place():
    """``ServiceType.register`` 就地追加，不替换枚举类。

    替换枚举会让 ``Service.__init__`` 里的 ``type_ is ServiceType.CLOSED``
    恒等判断失效（旧枚举的 CLOSED 不再是同一对象），所以必须就地追加。
    """
    from ATRI.service import Service

    before = Service.ServiceType
    member = Service.ServiceType.register("TMPTYPE", "临时类型")

    try:
        assert Service.ServiceType is before, "枚举类本身不能被替换"
        assert member.name == "TMPTYPE"
        assert member.value == "临时类型"
        assert member.key == "tmptype"
        assert Service.ServiceType["TMPTYPE"] is member
        assert Service.ServiceType("临时类型") is member
        assert Service.ServiceType.CLOSED.name == "CLOSED"
        # 成员顺序：新类型追加在末尾
        assert [t.name for t in Service.ServiceType][-1] == "TMPTYPE"
    finally:
        # 就地撤回，避免污染同一进程内的其它用例
        Service.ServiceType._member_map_.pop("TMPTYPE", None)
        Service.ServiceType._value2member_map_.pop("临时类型", None)
        names = Service.ServiceType._member_names_
        if isinstance(names, dict):
            names.pop("TMPTYPE", None)
        elif "TMPTYPE" in names:
            names.remove("TMPTYPE")
        if "TMPTYPE" in Service.ServiceType.__dict__:
            delattr(Service.ServiceType, "TMPTYPE")

    assert "TMPTYPE" not in [t.name for t in Service.ServiceType]


def test_register_is_idempotent_for_same_label():
    """重载插件会重复注册：同名同展示名直接返回已有成员。"""
    from ATRI.service import Service

    first = Service.ServiceType.register("TMPIDEM", "幂等类型")
    second = Service.ServiceType.register("tmpidem", "幂等类型")

    try:
        assert first is second
    finally:
        Service.ServiceType._member_map_.pop("TMPIDEM", None)
        Service.ServiceType._value2member_map_.pop("幂等类型", None)
        names = Service.ServiceType._member_names_
        if isinstance(names, dict):
            names.pop("TMPIDEM", None)
        elif "TMPIDEM" in names:
            names.remove("TMPIDEM")
        if "TMPIDEM" in Service.ServiceType.__dict__:
            delattr(Service.ServiceType, "TMPIDEM")


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("", "空名"),
        ("bad name", "带空格"),
        ("bad-name!", "带符号"),
        ("NAMEONLY", ""),
    ],
)
def test_register_rejects_invalid_input(name, label):
    from ATRI.exceptions import ServiceRegisterError
    from ATRI.service import Service

    with pytest.raises(ServiceRegisterError):
        Service.ServiceType.register(name, label)


def test_register_rejects_conflicting_name_or_label():
    """同名换展示名、或展示名撞已有成员，都要报错而不是静默覆盖。"""
    from ATRI.exceptions import ServiceRegisterError
    from ATRI.service import Service

    with pytest.raises(ServiceRegisterError):
        Service.ServiceType.register("SYSTEM", "别的名字")
    with pytest.raises(ServiceRegisterError):
        Service.ServiceType.register("NEWLABEL", "系统服务")


def test_registered_type_flows_through_consumers():
    """新类型要能一路流到统计、帮助页与商店兼容校验。"""
    from ATRI.service import Service, ServiceTools

    Service.ServiceType.register("FLOWTYPE", "流程类型")
    try:
        plugin = Service("流程服务", "d", "1.0.0", Service.ServiceType.FLOWTYPE)
        info = plugin.get_info()

        assert info.type == "流程类型"
        assert Service.ServiceType(info.type).name == "FLOWTYPE"
        assert "流程类型" in ServiceTools.get_typed_service_dict()

        from ATRI.system.help.data_source import Helper

        Helper.get_typed_services(force=True)
        assert "流程服务" in Helper.service_dict.get("FLOWTYPE", [])

        from ATRI.system.plugin_store import compat

        assert "流程类型" in compat.known_types()
        assert compat.normalize_type("flowtype") == "流程类型"
    finally:
        ServiceTools.service_list.pop("流程服务", None)
        Service.ServiceType._member_map_.pop("FLOWTYPE", None)
        Service.ServiceType._value2member_map_.pop("流程类型", None)
        names = Service.ServiceType._member_names_
        if isinstance(names, dict):
            names.pop("FLOWTYPE", None)
        elif "FLOWTYPE" in names:
            names.remove("FLOWTYPE")
        if "FLOWTYPE" in Service.ServiceType.__dict__:
            delattr(Service.ServiceType, "FLOWTYPE")
