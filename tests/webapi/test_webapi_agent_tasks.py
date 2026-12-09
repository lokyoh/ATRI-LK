"""WebUI 的定时任务接口。

管理端意义上是「看全」的：所有 bot、所有会话的任务都在这里，而不是像群里的
``/agent.任务列表`` 那样只能看本机器人的。这一层不做归属过滤，但**不能**
因此就能删到别的服务的作业——所以取消前必须先确认这个 id 真的是 agent 的。
"""

import asyncio
import json

import pytest


def _api():
    from ATRI.system.webapi.api.tabs.agent import tasks

    return tasks


def _endpoint(path: str):
    """FastAPI 的 @router.get 会把模块级函数名换成路由对象，
    原函数只挂在 route.endpoint 上，所以测试从路由表里取。"""
    for route in _api().router.routes:
        if route.path == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def _task_mod():
    from ATRI.system.agent.agent import task

    return task


class _Row:
    def __init__(self, task):
        self.key = f"ATRI:agent:{task['id']}"
        self.trigger_args = (
            json.dumps({"run_date": "2100-01-01T00:00:00"})
            if task.get("kind") == "once"
            else "{}"
        )
        self.job_kwargs = json.dumps({"task": task}, ensure_ascii=False)
        self.name = f"agent:{task['id']}"
        self.trigger = task.get("kind", "date")
        self.created_at = task.get("created_at", 1700000000)


def _task(task_id="abc123", bot_id="3000000001", **over):
    task = {
        "id": task_id,
        "name": "提醒起床",
        "kind": "once",
        "run_at": 4102444800,  # 2100 年
        "chat_id": "100000001",
        "message": "提醒测试用户起床",
        "created_at": 1700000000,
        "bot_id": bot_id,
        "user_id": "2000000001",
    }
    task.update(over)
    return task


def _patch(monkeypatch, tasks):
    mod = _task_mod()

    async def fake_load():
        return [_Row(t) for t in tasks]

    monkeypatch.setattr(mod, "_load_rows", fake_load)


# ---------------------------------------------------------- 列表


def test_lists_every_bot_and_chat(monkeypatch):
    """管理端要能看全，不受 bot / 会话归属限制。"""
    _patch(
        monkeypatch,
        [
            _task("a1", bot_id="111", chat_id="g1"),
            _task("a2", bot_id="222", chat_id="g2"),
        ],
    )

    res = asyncio.run(_endpoint("/get_tasks")())

    assert res.suc is True
    assert {t.id for t in res.data} == {"a1", "a2"}
    assert {t.bot_id for t in res.data} == {"111", "222"}
    assert {t.chat_id for t in res.data} == {"g1", "g2"}


def test_list_reports_human_readable_when(monkeypatch):
    """前端要直接展示「9 分钟后」这种话，不自己算时间。"""
    _patch(monkeypatch, [_task()])

    res = asyncio.run(_endpoint("/get_tasks")())

    assert res.data[0].when


def test_list_marks_kind_label(monkeypatch):
    _patch(
        monkeypatch,
        [
            _task("a1", kind="once"),
            _task("a2", kind="cron", spec={"hour": 8, "minute": 0}),
        ],
    )

    res = asyncio.run(_endpoint("/get_tasks")())

    labels = {t.id: t.kind_label for t in res.data}
    assert labels["a1"] == "一次性"
    assert labels["a2"] == "每天"


def test_list_surfaces_tasks_without_bot(monkeypatch):
    """无去向的任务要露出来（前端据此提示），不能静默隐藏。"""
    _patch(monkeypatch, [_task("a1", bot_id="")])

    res = asyncio.run(_endpoint("/get_tasks")())

    assert res.data[0].bot_id == ""
    assert res.data[0].id == "a1"


def test_list_is_empty_and_quiet(monkeypatch):
    _patch(monkeypatch, [])

    res = asyncio.run(_endpoint("/get_tasks")())

    assert res.suc is True
    assert res.data == []


def test_list_never_leaks_private_keys(monkeypatch):
    """任务字典里的内部字段不该原样丢给前端。"""
    _patch(monkeypatch, [_task()])

    res = asyncio.run(_endpoint("/get_tasks")())

    dumped = res.data[0].model_dump()
    assert set(dumped) == {
        "id",
        "name",
        "kind",
        "kind_label",
        "message",
        "chat_id",
        "bot_id",
        "user_id",
        "when",
        "run_at",
        "spec",
        "created_at",
    }


# ---------------------------------------------------------- 取消


def test_cancel_existing_task(monkeypatch):
    _patch(monkeypatch, [_task("a1")])
    cancelled = []

    async def fake_cancel(task_id, chat_id=None, bot_id=None):
        cancelled.append(task_id)
        return True

    monkeypatch.setattr(_task_mod(), "cancel", fake_cancel)

    res = asyncio.run(_endpoint("/cancel_task")("a1"))

    assert res.suc is True
    assert cancelled == ["a1"]


def test_cancel_unknown_task_is_404(monkeypatch):
    """不属于 agent 的作业不能碰：先查存在性，查不到就拒。"""
    _patch(monkeypatch, [])
    called = []

    async def fake_cancel(task_id, chat_id=None, bot_id=None):
        called.append(task_id)
        return True

    monkeypatch.setattr(_task_mod(), "cancel", fake_cancel)

    res = asyncio.run(_endpoint("/cancel_task")("nope"))

    assert res.suc is False
    assert called == [], "不存在的任务不该走到 cancel"


def test_cancel_reports_failure(monkeypatch):
    _patch(monkeypatch, [_task("a1")])

    async def fake_cancel(task_id, chat_id=None, bot_id=None):
        return False

    monkeypatch.setattr(_task_mod(), "cancel", fake_cancel)

    res = asyncio.run(_endpoint("/cancel_task")("a1"))

    assert res.suc is False


@pytest.mark.parametrize("bad", ["", "../../etc", "a1;drop"])
def test_cancel_does_not_inject_into_unknown_ids(monkeypatch, bad):
    """奇怪的 id 只会「找不到」，不会被当成别的作业。"""
    _patch(monkeypatch, [_task("a1")])

    res = asyncio.run(_endpoint("/cancel_task")(bad))

    assert res.suc is False


# ---------------------------------------------------------- 注册


def test_routes_are_registered():
    from ATRI.system.webapi.api.tabs.agent import router

    paths = {route.path for route in router.routes}

    assert "/agent/get_tasks" in paths
    assert "/agent/cancel_task" in paths


def test_endpoints_have_the_expected_names():
    assert _endpoint("/get_tasks").__name__ in ("_", "get_tasks")
    assert _endpoint("/cancel_task").__name__ in ("_", "cancel_task")


def test_routes_require_authentication():
    """管理端接口必须带鉴权，否则谁都能看别人群的提醒内容。"""
    from ATRI.system.webapi.api.tabs.agent import router

    checked = 0
    for route in router.routes:
        if route.path in ("/agent/get_tasks", "/agent/cancel_task"):
            checked += 1
            assert route.dependencies, f"{route.path} 缺少鉴权"
    assert checked == 2
