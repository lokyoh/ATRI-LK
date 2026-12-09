"""插件商店并发保护的回归。

背景：安装/更新/卸载都会写 ``plugins/<插件名>`` 同一目录。命令与 WebUI
同时触发时，两个 ``git clone`` 会互相踩，``_safe_rmtree`` 与 clone 交叉执行
还会留下半成品目录。

约定：
- 同一插件的安装/更新/卸载互斥
- 不同插件能并行（不因为无关插件被堵住）
- 锁在跨 event loop 时可重用（测试每次 ``asyncio.run`` 都是新 loop）
"""

import asyncio

import anyio


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


def _versions():
    from ATRI.system.plugin_store import versions

    return versions


def _transaction():
    from ATRI.system.plugin_store import transaction

    return transaction


def _paths():
    from ATRI.system.plugin_store import paths

    return paths


def _deps():
    from ATRI.system.plugin_store import deps

    return deps


def _service():
    from ATRI import service

    return service


def _state():
    from ATRI.system.plugin_store import state

    return state


def _entry(plugin_name: str):
    return _data_source().PluginEntry.from_mapping(
        plugin_name, {"path": f"plugins.{plugin_name}", "is_dir": True}
    )


def test_same_plugin_is_serialized():
    """同一插件的两次操作不能同时在临界区里。"""
    order = []

    async def run(tag):
        async with _state().install_lock_for("同一插件"):
            order.append(f"{tag}-enter")
            await anyio.sleep(0.05)
            order.append(f"{tag}-exit")

    async def main():
        async with anyio.create_task_group() as tg:
            tg.start_soon(run, "A")
            tg.start_soon(run, "B")

    asyncio.run(main())

    # A 完全结束后 B 才能进，中间不能交错
    assert order == ["A-enter", "A-exit", "B-enter", "B-exit"]


def test_different_plugins_run_in_parallel():
    """不同插件互不阻塞：总耗时应接近单次而非两倍。"""
    marks = []

    async def run(name):
        async with _state().install_lock_for(name):
            marks.append(f"{name}-enter")
            await anyio.sleep(0.1)
            marks.append(f"{name}-exit")

    async def main():
        async with anyio.create_task_group() as tg:
            tg.start_soon(run, "插件甲")
            tg.start_soon(run, "插件乙")

    asyncio.run(main())

    # 两者同时进入才说明没有互相串行
    assert marks[0].endswith("-enter") and marks[1].endswith("-enter")


def test_lock_is_per_plugin_object():
    assert _state().install_lock_for("甲") is _state().install_lock_for("甲")
    assert _state().install_lock_for("甲") is not _state().install_lock_for("乙")


def test_lock_survives_multiple_event_loops():
    """模块级锁不能绑死在某个 loop 上（asyncio.Lock 会）。

    测试里每次 ``asyncio.run`` 都新建 loop，全局 ``asyncio.Lock`` 只要
    发生过一次竞争就会抛「bound to a different event loop」。
    """

    async def contend():
        async with _state().install_lock_for("跨循环插件"):
            await anyio.sleep(0.01)

    async def main():
        async with anyio.create_task_group() as tg:
            tg.start_soon(contend)
            tg.start_soon(contend)

    # 第一次制造竞争，第二次换 loop 再用同一把锁
    asyncio.run(main())
    asyncio.run(main())


def test_install_holds_lock_during_work(monkeypatch):
    """安装流程必须在锁内执行，否则并发保护形同虚设。"""
    ds = _data_source()
    observed = {}

    async def fake_install(plugin_name, entry, load):
        lock = _state().install_lock_for(plugin_name)
        observed["locked"] = lock.locked()

    monkeypatch.setattr(
        ds.PluginManager, "plugin_list", {"演示": {"path": "plugins.demo"}}
    )
    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(fake_install))

    asyncio.run(ds.PluginManager.install_plugin("演示"))

    assert observed["locked"] is True, "安装期间应持有该插件的锁"


def test_update_holds_lock_during_work(monkeypatch):
    ds = _data_source()
    observed = {}

    async def fake_install(plugin_name, entry, load):
        observed["locked"] = _state().install_lock_for(plugin_name).locked()

    async def no_update(_name):
        return ("1.0.0", "1.1.0")

    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "version": "1.1.0"}},
    )
    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(fake_install))
    monkeypatch.setattr(
        ds.PluginManager, "check_update", classmethod(lambda cls, n: no_update(n))
    )
    monkeypatch.setattr(_versions(), "same_version", lambda a, b: False)
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {"演示": object()}, raising=False
    )

    asyncio.run(ds.PluginManager.update_plugin("演示"))

    assert observed.get("locked") is True


def test_remove_holds_lock_during_work(monkeypatch, tmp_path):
    ds = _data_source()
    observed = {}

    async def fake_unload(_name):
        observed["locked"] = _state().install_lock_for("演示").locked()

    monkeypatch.setattr(_deps(), "uninstall_package", lambda p: None)
    monkeypatch.setattr(_paths(), "safe_rmtree", lambda p: None)
    monkeypatch.setattr(
        ds.PluginRuntimeManager, "unload_plugin", staticmethod(fake_unload)
    )
    monkeypatch.setattr(_transaction(), "remove_service_files", lambda n: None)
    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "is_dir": True}},
    )
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {"演示": object()}, raising=False
    )
    monkeypatch.chdir(tmp_path)
    (tmp_path / "plugins" / "demo").mkdir(parents=True)

    asyncio.run(ds.PluginManager.remove_plugin("演示"))

    assert observed.get("locked") is True
