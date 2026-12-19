"""插件商店第 12/13 项的回归。

12. 安装/更新/卸载的进度对外可见（阶段 + 耗时），供 WebUI 轮询
13. 已装的仓库型插件要能读到本地 meta.yml，补上只在 meta.yml 里声明的框架版本
"""

import asyncio

import pytest


def _progress():
    from ATRI.system.plugin_store import progress

    return progress


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


@pytest.fixture(autouse=True)
def _clean_progress():
    _progress().clear()
    yield
    _progress().clear()


# ------------------------------------------------------------ 12. 进度上报


def test_start_records_stage():
    p = _progress()
    p.start("演示", "install")

    items = p.snapshot()

    assert len(items) == 1
    assert items[0]["name"] == "演示"
    assert items[0]["action"] == "install"
    assert items[0]["stage"] == "queued"
    assert items[0]["stage_label"] == "排队中"
    assert items[0]["done"] is False


def test_update_changes_stage_and_detail():
    p = _progress()
    p.start("演示", "install")
    p.update("演示", "fetch", "plugins.demo")

    item = p.snapshot()[0]

    assert item["stage"] == "fetch"
    assert item["detail"] == "plugins.demo"
    assert item["stage_label"] == "下载中"


def test_finish_marks_done():
    p = _progress()
    p.start("演示", "install")
    p.finish("演示", ok=True, message="安装完成")

    item = p.snapshot()[0]

    assert item["done"] is True
    assert item["ok"] is True
    assert item["stage"] == "done"
    assert item["message"] == "安装完成"


def test_finish_failure_marks_failed():
    p = _progress()
    p.start("演示", "install")
    p.finish("演示", ok=False, message="校验未通过")

    item = p.snapshot()[0]

    assert item["done"] is True
    assert item["ok"] is False
    assert item["stage"] == "failed"
    assert item["stage_label"] == "失败"


def test_update_ignored_after_finish():
    """已完成的任务不该被后续 update 改写阶段。"""
    p = _progress()
    p.start("演示", "install")
    p.finish("演示", ok=True)
    p.update("演示", "deps")

    assert p.snapshot()[0]["stage"] == "done"


def test_is_busy_reflects_running_tasks():
    p = _progress()
    assert p.is_busy() is False

    p.start("甲", "install")
    assert p.is_busy() is True

    p.finish("甲", ok=True)
    assert p.is_busy() is False


def test_snapshot_orders_running_first():
    p = _progress()
    p.start("已完成", "install")
    p.finish("已完成", ok=True)
    p.start("进行中", "update")

    items = p.snapshot()

    assert items[0]["name"] == "进行中"
    assert items[0]["done"] is False


def test_snapshot_caps_finished_entries():
    p = _progress()
    for i in range(p._FINISHED_KEEP + 10):
        p.start(f"插件{i}", "install")
        p.finish(f"插件{i}", ok=True)

    assert len(p.snapshot()) <= p._FINISHED_KEEP


def test_elapsed_is_reported():
    p = _progress()
    p.start("演示", "install")
    p.update("演示", "deps")

    assert "elapsed" in p.snapshot()[0]


def test_install_reports_progress(monkeypatch):
    """install_plugin 全程要有进度，结束置 done。"""
    ds = _data_source()
    p = _progress()
    stages = []

    async def fake_install(plugin_name, entry, load):
        stages.append(ds.progress.snapshot()[0]["stage"])
        ds.progress.update(plugin_name, "validate")
        stages.append(ds.progress.snapshot()[0]["stage"])

    monkeypatch.setattr(
        ds.PluginManager, "plugin_list", {"演示": {"path": "plugins.demo"}}
    )
    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(fake_install))

    asyncio.run(ds.PluginManager.install_plugin("演示"))

    item = p.snapshot()[0]
    assert item["action"] == "install"
    assert item["done"] is True
    assert "queued" in stages


def test_install_failure_marks_progress_failed(monkeypatch):
    ds = _data_source()
    p = _progress()

    async def boom(plugin_name, entry, load):
        raise ds.PluginError("下载失败")

    monkeypatch.setattr(
        ds.PluginManager, "plugin_list", {"演示": {"path": "plugins.demo"}}
    )
    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(boom))

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.install_plugin("演示"))

    item = p.snapshot()[0]
    assert item["done"] is True
    assert item["ok"] is False


def test_progress_endpoint_exposes_snapshot(monkeypatch):
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    _progress().start("演示", "install")
    route = next(
        r
        for r in store.router.routes
        if getattr(r, "path", "") == "/store/get_store_progress"
    )
    result = asyncio.run(route.endpoint()).model_dump()

    assert result["suc"] is True
    assert result["data"][0]["name"] == "演示"


# ------------------------------------------------- 13. 本地 meta.yml 补全


def test_read_local_meta_returns_mapping(tmp_path, monkeypatch):
    ds = _data_source()
    plugin = tmp_path / "plugins" / "demo"
    plugin.mkdir(parents=True)
    (plugin / "meta.yml").write_text(
        "name: demo\nframework: '0.24'\nversion: 1.0.0\n", encoding="utf-8"
    )

    # target_path 以 cwd 为基准，这里必须给绝对路径才指向 tmp_path
    meta = ds.PluginManager.read_local_meta(
        "演示", {"path": str(plugin), "is_dir": True}
    )

    assert meta.get("framework") == "0.24"


def test_read_local_meta_is_plain_staticmethod():
    """别再叠 @classmethod：3.13 起链式描述符被移除，会多塞一个 cls。"""
    import inspect

    ds = _data_source()

    descriptor = inspect.getattr_static(ds.PluginManager, "read_local_meta")

    assert isinstance(descriptor, staticmethod)


def test_read_local_meta_missing_returns_empty(tmp_path):
    ds = _data_source()

    meta = ds.PluginManager.read_local_meta(
        "演示", {"path": str(tmp_path / "nope"), "is_dir": True}
    )

    assert meta == {}


def test_read_local_meta_broken_yaml_returns_empty(tmp_path):
    ds = _data_source()
    plugin = tmp_path / "plugins" / "demo"
    plugin.mkdir(parents=True)
    (plugin / "meta.yml").write_text("framework: [unclosed\n", encoding="utf-8")

    meta = ds.PluginManager.read_local_meta(
        "演示", {"path": str(plugin), "is_dir": True}
    )

    assert meta == {}


def test_store_api_uses_local_meta_and_ignores_lkapi(tmp_path, monkeypatch):
    """本地 meta.yml 补框架声明；已弃用的 lkapi 字段不进入响应。"""
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    ds = _data_source()
    plugin = tmp_path / "plugins" / "demo"
    plugin.mkdir(parents=True)
    (plugin / "meta.yml").write_text(
        "name: 演示\nversion: 1.0.0\nframework: '0.24'\nlkapi: 2\n",
        encoding="utf-8",
    )

    normalized = {
        "演示": _entries().normalize_entry(
            "演示", {"path": str(plugin), "is_dir": True, "version": "1.0.0"}
        )
    }

    async def fake_list():
        return normalized

    async def no_update(_name):
        return None

    monkeypatch.setattr(
        ds.PluginManager, "get_plugin_list", classmethod(lambda cls: fake_list())
    )
    monkeypatch.setattr(ds.PluginManager, "plugin_list", normalized, raising=False)
    monkeypatch.setattr(
        ds.PluginManager, "check_update", classmethod(lambda cls, n: no_update(n))
    )

    route = next(
        r
        for r in store.router.routes
        if getattr(r, "path", "") == "/store/get_plugin_store"
    )
    data = asyncio.run(route.endpoint()).model_dump()["data"]
    item = data["plugin_list"][0]

    assert item["require_framework"] == "0.24"
    assert "require_lkapi" not in item
    assert "lkapi_note" not in item
