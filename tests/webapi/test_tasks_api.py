"""T2 / J1 进程内长任务框架与 WebAPI 任务中心。"""

import asyncio

import pytest


@pytest.fixture(autouse=True)
def _clean_tasks():
    from ATRI import tasks

    tasks.clear()
    yield
    tasks.clear()


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def test_task_lifecycle_success_and_stage_updates():
    from ATRI import tasks

    async def scenario():
        seen = []

        async def factory(task_id: str) -> dict:
            await asyncio.sleep(0)
            tasks.update(task_id, stage="下载中", detail="firefox")
            seen.append(tasks.get(task_id).stage)
            await asyncio.sleep(0)
            return {"ok": 1}

        record = tasks.submit("demo", "演示任务", factory)
        assert record.id
        done = await tasks.wait(record.id, timeout=1)
        return record.id, done, seen

    task_id, done, seen = asyncio.run(scenario())

    assert seen == ["下载中"]
    assert done is not None
    assert done.done is True
    assert done.ok is True
    assert done.result == {"ok": 1}
    assert done.stage == "已完成"
    history = tasks.list_tasks()
    assert history[0]["id"] == task_id
    assert history[0]["done"] is True


def test_task_failure_records_error():
    from ATRI import tasks

    async def scenario():
        async def boom(task_id: str) -> None:
            raise RuntimeError("炸了")

        record = tasks.submit("demo", "失败任务", boom)
        return await tasks.wait(record.id, timeout=1)

    done = asyncio.run(scenario())

    assert done is not None
    assert done.done is True
    assert done.ok is False
    assert done.status == tasks.STATUS_FAILED
    assert "炸了" in done.error


def test_tasks_routes_registered_and_require_auth():
    from ATRI.system.webapi.api.tasks import router

    paths = {getattr(route, "path", "") for route in router.routes}
    assert {"/tasks/list", "/tasks/history", "/tasks/{task_id}"} <= paths
    for route in router.routes:
        assert route.dependant.dependencies, route.path


def test_tasks_list_and_detail_endpoints():
    from ATRI import tasks
    from ATRI.system.webapi.api.tasks import router

    async def scenario():
        async def factory(task_id: str) -> dict:
            await asyncio.sleep(0)
            return {"value": 42}

        record = tasks.submit("demo", "演示", factory)
        await tasks.wait(record.id, timeout=1)
        listed = await _endpoint(router, "/tasks/list")(limit=10, done_only=False)
        detail = await _endpoint(router, "/tasks/{task_id}")(record.id)
        missing = await _endpoint(router, "/tasks/{task_id}")("nope")
        return record.id, listed, detail, missing

    task_id, listed, detail, missing = asyncio.run(scenario())

    assert listed.suc is True
    assert listed.data[0]["id"] == task_id
    assert detail.suc is True
    assert detail.data["result"] == {"value": 42}
    assert missing.suc is False
    assert missing.code == 404


def test_store_install_submits_task_and_passes_task_id(monkeypatch):
    from ATRI.system.plugin_store.data_source import PluginManager
    from ATRI.system.webapi.api.tabs.plugin_manage import store
    from ATRI.system.webapi.api.tabs.plugin_manage.model import PluginRequest

    captured = {}

    async def fake_install(plugin_name, load=False, force=False, task_id=""):
        captured["args"] = (plugin_name, load, force, task_id)
        return None

    monkeypatch.setattr(PluginManager, "install_plugin", fake_install)

    async def scenario():
        from ATRI import tasks

        res = await _endpoint(store.router, "/store/install_plugin")(
            PluginRequest(service="demo", force=True)
        )
        record = await tasks.wait(res.data.task_id, timeout=1)
        return res, record

    res, record = asyncio.run(scenario())

    assert res.suc is True
    assert res.code == 202
    assert res.data.kind == "store.install"
    assert captured["args"][0] == "demo"
    assert captured["args"][1] is True
    assert captured["args"][2] is True
    assert captured["args"][3] == res.data.task_id
    assert record is not None and record.ok is True


def test_backup_create_submits_task(monkeypatch, tmp_path):
    import ATRI.system.backup as backup_system
    from ATRI.system.webapi.api.tabs.backup import router

    target = tmp_path / "atri-backup-20260101-000000.zip"
    target.write_bytes(b"zip")

    async def fake_create():
        return str(target)

    monkeypatch.setattr(backup_system, "create_backup", fake_create)

    async def scenario():
        from ATRI import tasks

        res = await _endpoint(router, "/backup/create_backup")()
        record = await tasks.wait(res.data.task_id, timeout=1)
        return res, record

    res, record = asyncio.run(scenario())

    assert res.suc is True
    assert res.code == 202
    assert res.data.kind == "backup.create"
    assert record is not None and record.ok is True
    assert record.result["name"] == target.name


def test_configure_update_submits_task(monkeypatch):
    from ATRI.system.update import Updater
    from ATRI.system.webapi.api.configure import router

    async def fake_update():
        return "更新完成，需重启"

    monkeypatch.setattr(Updater, "update", staticmethod(fake_update))

    async def scenario():
        from ATRI import tasks

        res = await _endpoint(router, "/configure/update")()
        record = await tasks.wait(res.data["task_id"], timeout=1)
        return res, record

    res, record = asyncio.run(scenario())

    assert res.suc is True
    assert res.code == 202
    assert res.data["kind"] == "system.update"
    assert record is not None and record.ok is True


def test_plugin_progress_mirrors_to_task():
    from ATRI import tasks
    from ATRI.system.plugin_store import progress

    progress.clear()
    try:

        async def scenario():
            gate = asyncio.Event()

            async def factory(task_id: str) -> dict:
                progress.start("演示", "install", task_id=task_id)
                progress.update("演示", "fetch", "plugins.demo")
                await gate.wait()
                return {"ok": 1}

            record = tasks.submit("store.install", "安装插件 演示", factory)
            await asyncio.sleep(0)
            mid = tasks.get(record.id)
            assert mid.stage == "下载中"
            assert mid.detail == "plugins.demo"
            gate.set()
            return await tasks.wait(record.id, timeout=1)

        done = asyncio.run(scenario())
        assert done is not None and done.ok is True
    finally:
        progress.clear()
