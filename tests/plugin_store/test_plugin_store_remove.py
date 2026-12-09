"""插件商店「移除插件」的路径处理回归。

回归的问题：``plugin.json`` 里登记的是点分模块路径（``plugins.anti_effort``），
``PluginManager.remove_plugin`` 把字符串 ``replace(".", "/")`` 之后直接交给
``uninstall_package(path: Path)``，后者第一行就 ``path.name``，于是抛
``AttributeError: 'str' object has no attribute 'name'``，插件永远卸不掉。
"""

import asyncio
from pathlib import Path

import pytest


def _data_source():
    # ATRI.system 导入时会碰 nonebot driver，等 conftest 初始化完再导入
    from ATRI.system.plugin_store import data_source

    return data_source


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


def _paths():
    from ATRI.system.plugin_store import paths

    return paths


def _package_manager():
    from ATRI.utils import package_manager

    return package_manager


def _deps():
    from ATRI.system.plugin_store import deps

    return deps


def _service():
    from ATRI import service

    return service


@pytest.mark.parametrize(
    ("raw", "expected_parts"),
    [
        ("plugins.anti_effort", ("plugins", "anti_effort")),
        ("plugins.rss.rss_mikanan", ("plugins", "rss", "rss_mikanan")),
        ("plugins.setu", ("plugins", "setu")),
        ("plugins/signin", ("plugins", "signin")),
        ("plugins\\signin", ("plugins", "signin")),
    ],
)
def test_to_plugin_path_returns_path(raw, expected_parts):
    """点分 / 正斜杠 / 反斜杠三种登记写法都要变成 Path。"""
    path = _entries().to_plugin_path(raw)

    assert path.parts == expected_parts
    # 关键：下游要能安全访问 .name（原报错点）
    assert path.name == expected_parts[-1]


def test_to_plugin_path_is_idempotent():
    """已经是 Path 的入参原样返回，不会被二次切分。"""
    path = _entries().to_plugin_path(Path("plugins") / "signin")

    assert isinstance(path, Path)
    assert path.parts == ("plugins", "signin")


def test_to_plugin_path_keeps_py_suffix():
    """点分写法末尾的 ``py`` 是文件后缀，不是目录层级。"""
    _data_source()

    path = _entries().to_plugin_path("plugins.coser.py")

    assert path.parts == ("plugins", "coser.py")
    assert path.suffix == ".py"


def test_to_plugin_path_rejects_empty():
    data_source = _data_source()

    with pytest.raises(data_source.PluginError):
        _entries().to_plugin_path("   ")


def test_uninstall_package_accepts_str(tmp_path, monkeypatch):
    """``uninstall_package`` 收到字符串不再抛 AttributeError。"""
    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "requirements.txt").write_text(
        "definitely-not-installed-pkg>=1.0\n", encoding="utf-8"
    )

    uninstall_calls = []
    monkeypatch.setattr(
        _package_manager(),
        "PackageManager",
        lambda: type(
            "FakePM",
            (),
            {"uninstall": lambda self, packages: uninstall_calls.append(packages)},
        )(),
    )

    # 传文件系统路径的字符串；依赖不在 package_requirements 里，不会真卸载
    _deps().uninstall_package(str(plugin_dir))
    assert uninstall_calls == []


def test_remove_plugin_passes_path_not_str(monkeypatch, tmp_path):
    """``remove_plugin`` 必须把 Path 交给 uninstall_package / _safe_rmtree。"""
    data_source = _data_source()
    plugin_name = "demo"
    plugin_rel = "plugins.demo"
    plugin_dir = tmp_path / plugin_rel.replace(".", "/")
    plugin_dir.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    received = {}

    def fake_uninstall_package(path):
        received["uninstall"] = path

    def fake_safe_rmtree(path):
        received["rmtree"] = path

    async def fake_unload(name):
        received["unload"] = name

    monkeypatch.setattr(_deps(), "uninstall_package", fake_uninstall_package)
    monkeypatch.setattr(_paths(), "safe_rmtree", fake_safe_rmtree)
    monkeypatch.setattr(
        data_source.PluginRuntimeManager, "unload_plugin", staticmethod(fake_unload)
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {plugin_name: {"path": plugin_rel, "is_dir": True}},
    )
    monkeypatch.setattr(
        _service().ServiceTools,
        "service_list",
        {plugin_name: object()},
    )

    asyncio.run(data_source.PluginManager.remove_plugin(plugin_name))

    assert isinstance(received["uninstall"], Path)
    assert isinstance(received["rmtree"], Path)
    assert received["rmtree"].parts == ("plugins", "demo")
    assert received["unload"] == plugin_name


def test_remove_plugin_works_when_index_lost_it(monkeypatch, tmp_path):
    """插件下架后索引里没有它，仍要能卸载。"""
    data_source = _data_source()
    plugin_name = "下架插件"
    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    removed = []

    class _Service:
        module_name = "plugins.demo"

    monkeypatch.setattr(_deps(), "uninstall_package", lambda p: None)
    monkeypatch.setattr(_paths(), "safe_rmtree", lambda p: removed.append(p))
    monkeypatch.setattr(data_source.PluginManager, "plugin_list", {}, raising=False)
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {plugin_name: _Service()}
    )
    monkeypatch.setattr(
        _service().ServiceTools,
        "get_service",
        classmethod(lambda cls, n: _Service()),
        raising=False,
    )

    async def fake_unload(_name):
        return None

    monkeypatch.setattr(
        data_source.PluginRuntimeManager, "unload_plugin", staticmethod(fake_unload)
    )

    asyncio.run(data_source.PluginManager.remove_plugin(plugin_name))

    assert removed, "索引里没有也要按本地落点删掉"
    assert removed[0].parts == ("plugins", "demo")


def test_remove_plugin_unlocatable_raises_clear_error(monkeypatch):
    """既不在索引、也推不出落点：给出可读提示，而不是静默失败。"""
    data_source = _data_source()
    monkeypatch.setattr(data_source.PluginManager, "plugin_list", {}, raising=False)
    monkeypatch.setattr(_service().ServiceTools, "service_list", {"幽灵": object()})
    monkeypatch.setattr(
        _service().ServiceTools,
        "get_service",
        classmethod(lambda cls, n: None),
        raising=False,
    )

    with pytest.raises(data_source.PluginError) as exc:
        asyncio.run(data_source.PluginManager.remove_plugin("幽灵"))

    assert "手动卸载" in exc.value.prompt
