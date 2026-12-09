"""插件商店六项缺陷的回归。

对应的问题：
1. 版本用字符串全等比较，``1.2`` 与 ``1.2.0`` 会被判成「需更新」且永久如此
2. 仓库型插件用 ``replace("\\", ".")`` 转模块名，POSIX 上是正斜杠会加载失败
3. ``remove_plugin`` 不清理 ``data/config`` 与 ``data/plugins`` 下的残留
5. ``/检查插件更新`` 把结果发给 ``update_all`` 而不是自己
6. ``/重载插件`` 声明「所有插件」却只重载一个，空参数时调错 matcher
7. 单个仓库型插件查询失败会打断整份列表
"""

import asyncio
from typing import ClassVar

import pytest


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


def _state():
    from ATRI.system.plugin_store import state

    return state


def _installer():
    from ATRI.system.plugin_store import installer

    return installer


def _deps():
    from ATRI.system.plugin_store import deps

    return deps


def _service():
    from ATRI import service

    return service


def _transaction():
    from ATRI.system.plugin_store import transaction

    return transaction


def _versions():
    from ATRI.system.plugin_store import versions

    return versions


def _store_source():
    """直接读命令层源码：包对象的 __file__ 指向 __init__.py，但取模块本身
    会触发 nonebot 初始化，所以在源码层做静态检查。"""
    from pathlib import Path

    import ATRI.system.plugin_store as pkg

    return Path(pkg.__path__[0]) / "__init__.py"


# ---------------------------------------------------------------- 1. 版本比较


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("1.2", "1.2.0", True),
        ("1.2.0", "1.2", True),
        ("1.10", "1.9", False),
        ("0.1", "0.10", False),
        ("2.0", "2.0.0", True),
        ("1.0.0", "1.0.1", False),
        ("github", "github", True),
        ("unknown", "1.0.0", False),
    ],
)
def test_same_version_compares_numerically(left, right, expected):
    assert _versions().same_version(left, right) is expected


def test_check_update_treats_padded_version_as_same(monkeypatch):
    """商店写 1.2.0、插件声明 1.2 时不该报「需更新」。"""
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "version": "1.2.0"}},
    )

    class FakeTools:
        service_list: ClassVar[dict] = {"演示": object()}

        def __init__(self, name):
            pass

        def load_service(self):
            return type("Info", (), {"version": "1.2"})()

    monkeypatch.setattr(_service(), "ServiceTools", FakeTools)

    assert asyncio.run(data_source.PluginManager.check_update("演示")) is None


def test_check_update_still_flags_real_change(monkeypatch):
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "version": "1.3.0"}},
    )

    class FakeTools:
        service_list: ClassVar[dict] = {"演示": object()}

        def __init__(self, name):
            pass

        def load_service(self):
            return type("Info", (), {"version": "1.2"})()

    monkeypatch.setattr(_service(), "ServiceTools", FakeTools)

    assert asyncio.run(data_source.PluginManager.check_update("演示")) == (
        "1.2",
        "1.3.0",
    )


# ------------------------------------------------------------ 2. 模块名转换


def test_github_plugin_loads_with_posix_path(monkeypatch):
    """POSIX 风格路径也要能正确转成模块名。"""
    data_source = _data_source()
    loaded = []

    async def fake_install(repo):
        return "plugins/atrilk_plugin_demo"

    monkeypatch.setattr(
        data_source.PluginManager, "install_github_plugin", staticmethod(fake_install)
    )
    monkeypatch.setattr(
        _installer(),
        "nonebot",
        type("NB", (), {"load_plugin": staticmethod(lambda p: loaded.append(p))})(),
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"演示": {"repo": "https://github.com/x/y"}},
    )

    asyncio.run(data_source.PluginManager.install_plugin("演示", load=True))

    assert loaded == ["plugins.atrilk_plugin_demo"]


def test_github_plugin_loads_with_windows_path(monkeypatch):
    data_source = _data_source()
    loaded = []

    async def fake_install(repo):
        return "plugins\\atrilk_plugin_demo"

    monkeypatch.setattr(
        data_source.PluginManager, "install_github_plugin", staticmethod(fake_install)
    )
    monkeypatch.setattr(
        _installer(),
        "nonebot",
        type("NB", (), {"load_plugin": staticmethod(lambda p: loaded.append(p))})(),
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"演示": {"repo": "https://github.com/x/y"}},
    )

    asyncio.run(data_source.PluginManager.install_plugin("演示", load=True))

    assert loaded == ["plugins.atrilk_plugin_demo"]


# ------------------------------------------------------- 3. 卸载清理残留文件


def test_remove_plugin_cleans_service_files(monkeypatch, tmp_path):
    """卸载后 data/ 下的服务配置与插件数据要一并清掉。

    ``CONFIG_DIR`` 等常量是相对进程 cwd 的 Path，所以本用例不能 chdir：
    否则待删文件的实际位置会与常量指向的位置错位，测的就不是同一份数据。
    """
    data_source = _data_source()
    from ATRI.dir import CONFIG_DIR, PLUGIN_CONFIG_DIR, PLUGIN_DATA_DIR

    name = "待清理插件"
    service_cfg = CONFIG_DIR / f"{name}.json"
    plugin_cfg = PLUGIN_CONFIG_DIR / f"{name}_config.json"
    data_dir = PLUGIN_DATA_DIR / name

    service_cfg.parent.mkdir(parents=True, exist_ok=True)
    plugin_cfg.parent.mkdir(parents=True, exist_ok=True)
    service_cfg.write_text("{}", encoding="utf-8")
    plugin_cfg.write_text("{}", encoding="utf-8")
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "keep.db").write_text("x", encoding="utf-8")

    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)

    async def fake_unload(_name):
        return None

    monkeypatch.setattr(
        data_source.PluginRuntimeManager, "unload_plugin", staticmethod(fake_unload)
    )
    monkeypatch.setattr(_deps(), "uninstall_package", lambda p: None)
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {name: {"path": str(plugin_dir), "is_dir": True}},
    )
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {name: object()}, raising=False
    )

    assert service_cfg.exists(), "前置条件：配置文件应已创建"
    asyncio.run(data_source.PluginManager.remove_plugin(name))

    assert not service_cfg.exists(), "服务配置应被删除"
    assert not plugin_cfg.exists(), "插件设置应被删除"
    assert not data_dir.exists(), "插件数据目录应被删除"


def test_remove_service_files_removes_all_three(monkeypatch):
    """单独验证清理函数覆盖三类残留。"""
    from ATRI.dir import CONFIG_DIR, PLUGIN_CONFIG_DIR, PLUGIN_DATA_DIR

    name = "清理单元测试插件"
    service_cfg = (CONFIG_DIR / f"{name}.json").resolve()
    plugin_cfg = (PLUGIN_CONFIG_DIR / f"{name}_config.json").resolve()
    data_dir = (PLUGIN_DATA_DIR / name).resolve()

    service_cfg.parent.mkdir(parents=True, exist_ok=True)
    plugin_cfg.parent.mkdir(parents=True, exist_ok=True)
    service_cfg.write_text("{}", encoding="utf-8")
    plugin_cfg.write_text("{}", encoding="utf-8")
    data_dir.mkdir(parents=True, exist_ok=True)

    _transaction().remove_service_files(name)

    assert not service_cfg.exists()
    assert not plugin_cfg.exists()
    assert not data_dir.exists()


def test_remove_service_files_tolerates_missing(monkeypatch):
    """文件不存在时不能报错。"""

    _transaction().remove_service_files("从未安装过的插件")


# --------------------------------------------------- 5/6. 命令层 matcher 引用


def _handlers():
    """按 AST 解析命令层源码，返回 {matcher 名: 该 handler 调用的 finish 目标}。"""
    import ast

    tree = ast.parse(_store_source().read_text(encoding="utf-8"))
    result = {}
    for node in tree.body:
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        if not node.decorator_list:
            continue
        dec = ast.unparse(node.decorator_list[0])
        if not dec.endswith(".handle()"):
            continue
        matcher = dec[: -len(".handle()")]
        targets = {
            ast.unparse(call.func)
            for call in ast.walk(node)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "finish"
        }
        result[matcher] = targets
    return result


@pytest.mark.parametrize(
    "matcher",
    [
        "plugins",
        "plugin_info",
        "add",
        "remove",
        "update",
        "check_update",
        "update_all",
        "reload",
    ],
)
def test_each_handler_replies_through_its_own_matcher(matcher):
    """每个命令的回复都必须走自己的 matcher。

    回归的问题：/检查插件更新 的结果发给了 /更新所有插件；/添加插件、
    /移除插件、/更新插件 的失败提示借用了 /插件详情 的 matcher。
    """
    targets = _handlers()[matcher]

    # 不回复是允许的（例如 /插件列表 只 send），但只要回复就必须是自己
    assert targets <= {f"{matcher}.finish"} or not targets


def test_check_update_declares_its_own_command():
    handlers = _handlers()

    assert "check_update" in handlers
    assert handlers["check_update"], "检查插件更新 必须给出结果"
    assert handlers["check_update"] <= {"check_update.finish"}


def test_reload_declares_single_plugin():
    """命令说明要与行为一致：只重载指定插件。"""
    import ast

    tree = ast.parse(_store_source().read_text(encoding="utf-8"))

    docs = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "on_command"
        ):
            name = node.targets[0].id
            doc = node.value.args[1].value
            docs[name] = doc

    assert docs["reload"] == "重新加载指定插件"
    assert _handlers()["reload"] <= {"reload.finish"}


# ------------------------------------------------- 7. 单条失败不打断列表


def test_check_update_swallows_github_error(monkeypatch):
    """仓库型插件查询失败时返回 None，让调用方继续处理下一条。"""
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"仓库": {"repo": "https://github.com/x/y", "version": "github"}},
    )
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {"仓库": object()}, raising=False
    )

    async def boom(repo):
        raise data_source.PluginError("网络不通")

    monkeypatch.setattr(
        data_source.PluginManager, "check_github_plugin_update", staticmethod(boom)
    )

    assert asyncio.run(data_source.PluginManager.check_update("仓库")) is None


# ------------------------------------ 版本比较必须按数值，不能按字符串


def test_check_github_update_treats_1_2_as_1_2_0(monkeypatch, tmp_path):
    """作者把 1.2 写成 1.2.0 不该永久提示需更新。"""
    ds = _data_source()
    repo = "https://github.com/x/y"
    plugin_dir = tmp_path / "y"
    plugin_dir.mkdir()
    (plugin_dir / "meta.yml").write_text("version: 1.2\n", encoding="utf-8")

    async def fake_meta(_repo):
        return {"version": "1.2.0"}

    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path)
    monkeypatch.setattr(
        ds.PluginManager, "get_github_plugin_meta", staticmethod(fake_meta)
    )

    result = asyncio.run(ds.PluginManager.check_github_plugin_update(repo))

    assert result["has_update"] is False, "1.2 与 1.2.0 是同一版本"


def test_install_state_treats_1_2_as_1_2_0(monkeypatch):
    """机器人侧 /插件列表 的「需更新」同样不能按字符串判。"""
    from ATRI.system import plugin_store

    class _Info:
        version = "1.2"

    class _FakeTools:
        service_list: ClassVar[dict] = {"演示": object()}

        def __init__(self, _name):
            pass

        def load_service(self):
            return _Info()

    monkeypatch.setattr(plugin_store, "ServiceTools", _FakeTools)

    state, version = asyncio.run(plugin_store._install_state("演示", "1.2.0"))

    assert state == "已安装", "1.2 与 1.2.0 是同一版本"
    assert version == "1.2.0"
