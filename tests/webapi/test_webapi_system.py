"""WebUI 的系统维护接口：备份、全局调度、记忆浏览、埋点统计。

这几个都是「管理端只读看全」的接口，测试重点是：
- 路由真的带上了对的前缀（写错前缀是最常见的低级错误）；
- 删除备份只认程序自己命名的文件，不能借机删任意路径；
- 调度接口操作不存在的任务时返回 404 而不是 500。
"""

import asyncio

import pytest


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def test_backup_and_scheduler_routes_registered():
    from ATRI.system.webapi.api.tabs.backup import router as backup
    from ATRI.system.webapi.api.tabs.scheduler import router as scheduler

    assert backup.prefix == "/backup"
    assert scheduler.prefix == "/scheduler"
    backup_paths = {getattr(route, "path", "") for route in backup.routes}
    scheduler_paths = {getattr(route, "path", "") for route in scheduler.routes}
    for path in (
        "/backup/get_backups",
        "/backup/create_backup",
        "/backup/delete_backup",
        "/backup/restore_backup",
    ):
        assert path in backup_paths, path
    for path in (
        "/scheduler/get_scheduler_jobs",
        "/scheduler/pause_scheduler_job",
        "/scheduler/resume_scheduler_job",
        "/scheduler/run_scheduler_job",
    ):
        assert path in scheduler_paths, path


def test_duplicate_nb_config_and_run_time_routes_removed():
    from ATRI.system.webapi.api.tabs.dashboard import router as dashboard
    from ATRI.system.webapi.api.tabs.main import router as main

    main_paths = {getattr(route, "path", "") for route in main.routes}
    dashboard_paths = {getattr(route, "path", "") for route in dashboard.routes}
    assert "/main/get_nb_config" not in main_paths
    assert "/main/get_run_time" not in main_paths
    assert "/main/get_nb_data" in main_paths
    assert "/dashboard/get_nonebot_config" in dashboard_paths
    assert "/dashboard/get_dashboard_config" not in dashboard_paths


def test_agent_memory_and_telemetry_routes_registered():
    from ATRI.system.webapi.api.tabs.agent import router

    paths = {getattr(route, "path", "") for route in router.routes}
    for path in (
        "/agent/get_memories",
        "/agent/get_memory_stats",
        "/agent/get_telemetry",
        "/agent/get_telemetry_raw",
        "/agent/get_memory_vector_status",
        "/agent/backfill_memory_vectors",
    ):
        assert path in paths, path


@pytest.fixture
def temp_backup_dir(tmp_path, monkeypatch):
    """把备份目录与配置指向临时目录，避免污染真实 data/backups。"""
    from ATRI.system.webapi.api.tabs import backup as api

    target = tmp_path / "backups"
    target.mkdir()

    class _Config:
        def get(self, key, default=None):
            return {
                "target_dir": str(target),
                "keep": 3,
                "include_db": False,
                "directories": ["data"],
                "enabled": True,
                "cron_hour": 4,
                "cron_minute": 30,
            }.get(key, default)

    monkeypatch.setattr(api, "backup_config", _Config(), raising=False)
    return target


def test_delete_backup_rejects_bad_name():
    from ATRI.system.webapi.api.tabs.backup import router

    result = asyncio.run(_endpoint(router, "/backup/delete_backup")("../../config.yml"))
    assert result.suc is False
    assert result.code == 400


def test_delete_backup_missing_returns_404(temp_backup_dir):
    from ATRI.system.webapi.api.tabs.backup import router

    result = asyncio.run(
        _endpoint(router, "/backup/delete_backup")("atri-backup-20260101-000000.zip")
    )
    assert result.suc is False
    assert result.code == 404


def test_restore_backup_rejects_bad_name():
    from ATRI.system.webapi.api.tabs.backup import router

    result = asyncio.run(
        _endpoint(router, "/backup/restore_backup")("../../config.yml")
    )
    assert result.suc is False
    assert result.code == 400


def test_restore_backup_missing_returns_404(temp_backup_dir):
    from ATRI.system.webapi.api.tabs.backup import router

    result = asyncio.run(
        _endpoint(router, "/backup/restore_backup")("atri-backup-20260101-000000.zip")
    )
    assert result.suc is False
    assert result.code == 404


@pytest.fixture
def probe_service():
    from ATRI.scheduler import SchedulerController

    name = "__webapi_scheduler_probe__"
    ctrl = SchedulerController(name)

    async def _noop():
        pass

    ctrl.add_job(_noop, "探针任务", "interval", seconds=60, persist=False)
    try:
        yield name
    finally:
        ctrl.remove_job("探针任务", forget=False)
        SchedulerController.service_schedulers.pop(name, None)


def test_scheduler_jobs_lists_all_services(probe_service):
    from ATRI.system.webapi.api.tabs.scheduler import router

    result = asyncio.run(_endpoint(router, "/scheduler/get_scheduler_jobs")(""))
    assert result.suc is True
    probe = [item for item in result.data if item.service == probe_service]
    assert [item.name for item in probe] == ["探针任务"]


def test_scheduler_unknown_job_returns_404():
    from ATRI.system.webapi.api.tabs.scheduler import SchedulerJobKey, router

    result = asyncio.run(
        _endpoint(router, "/scheduler/pause_scheduler_job")(
            SchedulerJobKey(service="不存在", name="不存在")
        )
    )
    assert result.suc is False
    assert result.code == 404


def test_scheduler_pause_and_resume_roundtrip(probe_service):
    from ATRI.scheduler import SchedulerController
    from ATRI.system.webapi.api.tabs.scheduler import SchedulerJobKey, router

    ctrl = SchedulerController(probe_service)
    key = SchedulerJobKey(service=probe_service, name="探针任务")

    assert (
        asyncio.run(_endpoint(router, "/scheduler/pause_scheduler_job")(key)).suc
        is True
    )
    assert ctrl.get_job("探针任务").is_paused is True

    assert (
        asyncio.run(_endpoint(router, "/scheduler/resume_scheduler_job")(key)).suc
        is True
    )
    assert ctrl.get_job("探针任务").is_paused is False


def test_memory_page_filters_by_keyword(monkeypatch):
    """记忆浏览只读：按关键词筛，返回结果里不含向量字段。"""
    from ATRI.system.agent.agent.memory import manage
    from ATRI.system.webapi.api.tabs.agent.memory import router

    rows = [
        {
            "id": 1,
            "content": "用户喜欢布丁",
            "importance": 0.8,
            "decay_rate": 1e-7,
            "metadata": {"chat_id": "123", "subject": "456"},
            "created_at": 1700000000.0,
            "last_accessed": 1700000000.0,
        },
        {
            "id": 2,
            "content": "用户住在海边",
            "importance": 0.5,
            "decay_rate": 1e-7,
            "metadata": {"chat_id": "456", "subject": "457"},
            "created_at": 1700000100.0,
            "last_accessed": 1700000100.0,
        },
    ]

    class _Database:
        @staticmethod
        def list_rows():
            return rows

    class _Manager:
        database = _Database()

    monkeypatch.setattr(manage, "memory_manager", _Manager())

    result = asyncio.run(_endpoint(router, "/get_memories")(keyword="布丁"))
    assert result.suc is True
    assert result.data.total == 1
    assert result.data.items[0].content == "用户喜欢布丁"
    # 下拉候选来自全量，不受筛选影响
    assert result.data.chats == ["123", "456"]
    assert not hasattr(result.data.items[0], "embedding")


def test_memory_vector_backfill_requires_model(monkeypatch):
    """没配向量模型时直接 400，不能空跑一趟还把 pending 算成 0。"""
    import ATRI.system.agent.agent.memory.manage as manage
    from ATRI.system.webapi.api.tabs.agent import memory as api

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return False

    monkeypatch.setattr(manage, "llm_manager", _LlM())

    endpoint = next(
        route.endpoint
        for route in api.router.routes
        if route.path == "/backfill_memory_vectors"
    )
    result = asyncio.run(endpoint(limit=5))
    assert result.suc is False
    assert result.code == 400
    assert "向量模型" in result.info


def test_memory_vector_backfill_loop(monkeypatch):
    """补算按重要度优先逐条进行；一次调用失败就停下并回报剩余。"""
    import ATRI.system.agent.agent.memory.manage as manage
    from ATRI.system.webapi.api.tabs.agent import memory as api

    pending = [
        {"id": 11, "content": "布丁", "model": "", "metadata": {}},
        {"id": 12, "content": "年糕", "model": "", "metadata": {}},
    ]
    state = {"updated": [], "calls": 0}

    class _Database:
        @staticmethod
        def vectors_needing_rebuild(model_id, limit=100):
            return pending[:limit]

        @staticmethod
        def update_embedding(mem_id, vector, model_id, expected_model=""):
            state["updated"].append(mem_id)
            return True

        @staticmethod
        def count_vectors_needing_rebuild(model_id):
            return max(0, len(pending) - len(state["updated"]))

    class _Manager:
        database = _Database()

    class _LlM:
        @staticmethod
        def has_slot(*_a, **_k):
            return True

        @staticmethod
        def embedding_identity():
            return ("edge", "m-1")

        async def call_agent(self, _slot, text, *_a, **_k):
            state["calls"] += 1

            class _Resp:
                def __init__(self):
                    self.content = [[float(len(text)), 1.0]]

            return _Resp()

    monkeypatch.setattr(manage, "memory_manager", _Manager())
    monkeypatch.setattr(manage, "llm_manager", _LlM())

    endpoint = next(
        route.endpoint
        for route in api.router.routes
        if route.path == "/backfill_memory_vectors"
    )
    result = asyncio.run(endpoint(limit=1))
    assert result.suc is True
    assert result.data.filled == 1
    assert result.data.pending == 1
    assert state["updated"] == [11]
