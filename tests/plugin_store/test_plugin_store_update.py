"""插件更新的回归。

重点是一个会丢数据的缺陷：非仓库型插件走「下载覆盖」，下载失败时清理逻辑
会删掉目标目录——不先备份，旧版本会跟着一起消失。仓库型有 git 回滚，
非仓库型原先没有任何保护。
"""

import asyncio

import pytest


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


def _transaction():
    from ATRI.system.plugin_store import transaction

    return transaction


def _paths():
    from ATRI.system.plugin_store import paths

    return paths


def _service():
    from ATRI import service

    return service


def _progress():
    from ATRI.system.plugin_store import progress

    return progress


@pytest.fixture(autouse=True)
def _clean_progress():
    _progress().clear()
    yield
    _progress().clear()


# ------------------------------------------------- 备份/恢复基础能力


def test_backup_and_restore_dir(tmp_path):
    _data_source()
    plugin = tmp_path / "demo"
    plugin.mkdir()
    (plugin / "__init__.py").write_text("old\n", encoding="utf-8")

    backup = _transaction().backup_plugin_dir(plugin)
    assert backup is not None and backup.exists()

    # 模拟更新失败后目录被清理掉
    _paths().safe_rmtree(plugin)
    assert not plugin.exists()

    _transaction().restore_plugin_dir(backup, plugin)

    assert plugin.exists()
    assert (plugin / "__init__.py").read_text(encoding="utf-8") == "old\n"

    _transaction().drop_backup(backup)


def test_backup_missing_path_returns_none(tmp_path):
    _data_source()

    assert _transaction().backup_plugin_dir(tmp_path / "nope") is None


def test_restore_without_backup_is_noop(tmp_path):
    _data_source()
    target = tmp_path / "demo"

    _transaction().restore_plugin_dir(None, target)  # 不应抛错

    assert not target.exists()


def test_backup_single_file_plugin(tmp_path):
    _data_source()
    target = tmp_path / "single.py"
    target.write_text("x = 1\n", encoding="utf-8")

    backup = _transaction().backup_plugin_dir(target)
    target.unlink()
    _transaction().restore_plugin_dir(backup, target)

    assert target.exists()
    assert target.read_text(encoding="utf-8") == "x = 1\n"

    _transaction().drop_backup(backup)


# --------------------------------------- 非仓库型插件更新失败要恢复旧版本


def _stub_update_env(monkeypatch, ds, plugin_dir, fail: bool):
    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": str(plugin_dir), "is_dir": True, "version": "1.1.0"}},
    )
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {"演示": object()}, raising=False
    )

    async def no_update(_name):
        return ("1.0.0", "1.1.0")

    monkeypatch.setattr(
        ds.PluginManager, "check_update", classmethod(lambda cls, n: no_update(n))
    )

    async def fake_install(plugin_name, entry, load):
        if fail:
            # 模拟下载失败时的清理：目录被删掉
            _paths().safe_rmtree(plugin_dir)
            raise ds.PluginError("下载失败")

    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(fake_install))

    async def fake_reload(_name):
        return None

    monkeypatch.setattr(
        ds.PluginRuntimeManager, "reload_plugin", staticmethod(fake_reload)
    )


def test_failed_update_restores_previous_version(monkeypatch, tmp_path):
    """下载失败把目录删了，也必须恢复出更新前的文件。"""
    ds = _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "__init__.py").write_text("旧版本\n", encoding="utf-8")

    _stub_update_env(monkeypatch, ds, plugin_dir, fail=True)

    ok, msg = asyncio.run(ds.PluginManager.update_plugin("演示"))

    assert ok is False
    assert "失败" in msg
    assert plugin_dir.exists(), "更新失败后旧版本目录必须还在"
    assert (plugin_dir / "__init__.py").read_text(encoding="utf-8") == "旧版本\n"


def test_successful_update_drops_backup(monkeypatch, tmp_path):
    ds = _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "__init__.py").write_text("旧版本\n", encoding="utf-8")

    _stub_update_env(monkeypatch, ds, plugin_dir, fail=False)

    ok, _ = asyncio.run(ds.PluginManager.update_plugin("演示"))

    assert ok is True


def test_failed_update_marks_progress_failed(monkeypatch, tmp_path):
    ds = _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()

    _stub_update_env(monkeypatch, ds, plugin_dir, fail=True)
    asyncio.run(ds.PluginManager.update_plugin("演示"))

    item = _progress().snapshot()[0]
    assert item["done"] is True
    assert item["ok"] is False


# -------------------------------------------------------------- force


def test_force_skips_up_to_date_check(monkeypatch, tmp_path):
    """已是最新时，force=True 仍应真的执行更新。"""
    ds = _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()

    called = []

    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": str(plugin_dir), "is_dir": True, "version": "1.0.0"}},
    )
    monkeypatch.setattr(
        _service().ServiceTools, "service_list", {"演示": object()}, raising=False
    )

    async def no_update(_name):
        return None

    monkeypatch.setattr(
        ds.PluginManager, "check_update", classmethod(lambda cls, n: no_update(n))
    )

    async def fake_install(plugin_name, entry, load):
        called.append(plugin_name)

    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(fake_install))

    async def fake_reload(_name):
        return None

    monkeypatch.setattr(
        ds.PluginRuntimeManager, "reload_plugin", staticmethod(fake_reload)
    )

    # 不 force：应当直接返回「无需更新」，且不执行安装
    ok, msg = asyncio.run(ds.PluginManager.update_plugin("演示"))
    assert ok is False
    assert "最新" in msg
    assert called == []

    # force：应当真的执行
    ok, _ = asyncio.run(ds.PluginManager.update_plugin("演示", force=True))
    assert ok is True
    assert called == ["演示"]


def test_up_to_date_message_mentions_force(monkeypatch, tmp_path):
    ds = _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    _stub_update_env(monkeypatch, ds, plugin_dir, fail=False)

    async def none_update(_name):
        return None

    monkeypatch.setattr(
        ds.PluginManager, "check_update", classmethod(lambda cls, n: none_update(n))
    )

    ok, msg = asyncio.run(ds.PluginManager.update_plugin("演示"))

    assert ok is False
    assert "强制" in msg or "重装" in msg


def test_webapi_passes_force(monkeypatch):
    """WebUI 的「强制更新」要真的传到后端。"""
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    ds = _data_source()
    seen = {}

    async def fake_update(plugin_name, force=False):
        seen["force"] = force
        return True, "ok"

    monkeypatch.setattr(
        ds.PluginManager,
        "update_plugin",
        classmethod(lambda cls, n, force=False, task_id="": fake_update(n, force)),
    )

    route = next(
        r
        for r in store.router.routes
        if getattr(r, "path", "") == "/store/update_plugin"
    )
    req = store.PluginRequest(service="演示", force=True)
    asyncio.run(route.endpoint(req))

    assert seen["force"] is True


def test_plugin_request_defaults_to_not_force():
    from ATRI.system.webapi.api.tabs.plugin_manage.model import PluginRequest

    assert PluginRequest(service="演示").force is False
