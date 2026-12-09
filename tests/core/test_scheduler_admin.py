"""阶段 5：调度管理命令与 SchedulerController 的管理接口。"""

import pytest

from ATRI.exceptions import BotRuntimeError
from ATRI.scheduler import SchedulerController
from ATRI.service import ServiceTools

PROBE = "__phase5_scheduler_probe__"


def _ds():
    from ATRI.system.scheduler_admin import data_source

    return data_source


async def _noop():
    pass


@pytest.fixture
def controller():
    ctrl = SchedulerController(PROBE)
    try:
        yield ctrl
    finally:
        for name in list(SchedulerController.service_schedulers.get(PROBE, {})):
            ctrl.remove_job(name, forget=False)
        SchedulerController.service_schedulers.pop(PROBE, None)


def _drop(service: str) -> None:
    ctrl = SchedulerController(service)
    for name in list(SchedulerController.service_schedulers.get(service, {})):
        ctrl.remove_job(name, forget=False)
    SchedulerController.service_schedulers.pop(service, None)


# ------------------------------------------------------------ SchedulerJob


def test_job_exposes_metadata(controller):
    job = controller.add_job(_noop, "探针", "interval", seconds=60)

    assert job.service == PROBE
    assert job.name == "探针"
    assert job.id == f"{PROBE}-探针"
    assert job.trigger_text.startswith("interval")
    assert job.is_paused == (job.next_run_time is None)


def test_pause_and_resume(controller):
    job = controller.add_job(_noop, "探针", "interval", seconds=3600)

    controller.pause_job("探针")
    assert job.is_paused is True

    controller.resume_job("探针")
    assert job.is_paused is False
    assert job.next_run_time is not None


def test_pause_unknown_job_raises(controller):
    with pytest.raises(BotRuntimeError):
        controller.pause_job("不存在")


def test_run_job_now_does_not_call_function(controller):
    calls = []

    async def probe():
        calls.append(1)

    job = controller.add_job(probe, "探针", "interval", seconds=3600)
    controller.pause_job("探针")

    controller.run_job_now("探针")

    assert calls == [], "只应改下次执行时间，不能直接调任务函数"
    assert job.is_paused is False
    assert job.next_run_time is not None


def test_run_job_now_unknown_job_raises(controller):
    with pytest.raises(BotRuntimeError):
        controller.run_job_now("不存在")


def test_run_job_now_removed_job_raises(controller, monkeypatch):
    controller.add_job(_noop, "已删除", "interval", seconds=3600)
    controller.pause_job("已删除")
    monkeypatch.setattr(
        "ATRI.scheduler.data_source.scheduler.get_job",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(BotRuntimeError):
        controller.run_job_now("已删除")


# ------------------------------------------------------------ 列表与格式化


def test_list_jobs_filters_service(controller):
    controller.add_job(_noop, "甲", "interval", seconds=60)
    other = SchedulerController("__phase5_other__")
    other.add_job(_noop, "乙", "interval", seconds=60)
    try:
        assert [job.name for job in SchedulerController.list_jobs(PROBE)] == ["甲"]
        names = [job.name for job in SchedulerController.list_jobs()]
        assert "甲" in names
        assert "乙" in names
    finally:
        _drop("__phase5_other__")


def test_iter_jobs_returns_triples(controller):
    controller.add_job(_noop, "探针", "interval", seconds=60)

    rows = _ds().iter_jobs(PROBE)

    assert [(service, name) for service, name, _ in rows] == [(PROBE, "探针")]


def test_describe_jobs(controller):
    controller.add_job(_noop, "探针", "interval", seconds=60)

    text = _ds().describe_jobs(PROBE)

    assert PROBE in text
    assert "探针" in text
    assert "运行中" in text or "已暂停" in text
    assert (
        _ds().describe_jobs("__no_such_service__")
        == "服务`__no_such_service__`下没有定时任务。"
    )


# ------------------------------------------------------------ 错过窗口


def test_scheduler_grace_default_is_not_one_second():
    """APScheduler 原生默认 1 秒，卡一下就整次跳过；这里锁住放宽后的默认值。"""
    from ATRI.scheduler.data_source import scheduler

    assert scheduler._job_defaults["misfire_grace_time"] >= 60
    assert scheduler._job_defaults["coalesce"] is True


def test_serialize_trigger_keeps_job_options():
    """job 级参数不能和触发器参数一起丢掉，否则重启后迟到窗口退回默认。"""
    from ATRI.scheduler.data_source import _serialize_trigger

    kind, args = _serialize_trigger(
        "cron", {"hour": 8, "minute": 0, "misfire_grace_time": 300}
    )
    assert kind == "cron"
    assert args["hour"] == 8
    assert args["__job_options__"] == {"misfire_grace_time": 300}


def test_serialize_trigger_drops_callback_args():
    """args / kwargs 是给任务函数的，不该当成触发器参数恢复。"""
    from ATRI.scheduler.data_source import _serialize_trigger

    _, args = _serialize_trigger(
        "cron", {"hour": 8, "args": [1], "kwargs": {"a": 1}, "max_instances": 2}
    )
    assert "args" not in args
    assert "kwargs" not in args
    assert args["__job_options__"] == {"max_instances": 2}


def test_serialize_trigger_keeps_jitter():
    """jitter 不在 fields 里，漏掉就恢复成完全不同的触发节奏。"""
    from apscheduler.triggers.cron import CronTrigger

    from ATRI.scheduler.data_source import _serialize_trigger

    _, args = _serialize_trigger(CronTrigger(hour=8, jitter=15), {})
    assert args["jitter"] == 15


async def test_job_grace_can_be_overridden():
    """显式参数仍可覆盖默认窗口。"""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from ATRI.scheduler.data_source import scheduler

    # 另建临时调度器，避免动到测试里可能已启动的真调度器。
    probe_scheduler = AsyncIOScheduler(
        timezone=scheduler.timezone, job_defaults=dict(scheduler._job_defaults)
    )

    async def probe():
        pass

    probe_scheduler.start(paused=True)
    try:
        default_job = probe_scheduler.add_job(probe, "interval", seconds=3600)
        long_job = probe_scheduler.add_job(
            probe, "interval", seconds=3600, misfire_grace_time=3600
        )
        assert default_job.misfire_grace_time == 60
        assert long_job.misfire_grace_time == 3600
    finally:
        probe_scheduler.shutdown(False)


# ------------------------------------------------------------ 暂停任务


def test_add_pause_job_registers_paused(controller):
    """这个方法之前把自己当成 func 传进去，一调用就 TypeError。"""
    job = controller.add_pause_job(_noop, "暂停任务", "interval", seconds=3600)

    assert job.is_paused is True
    assert job.trigger_text.startswith("interval")


async def test_run_job_now_restores_paused_state(controller):
    """「立即执行一次」不等于「恢复任务」：跑完要重新暂停。"""
    from types import SimpleNamespace

    from ATRI.scheduler import data_source as ds

    job = controller.add_job(_noop, "探针", "interval", seconds=3600)
    controller.pause_job("探针")

    controller.run_job_now("探针")
    # 为了这次执行先解除暂停，并打上「跑完再暂停」的标记
    assert job.is_paused is False
    assert job.id in ds._pause_after_run

    # 执行结束时调度器会派发事件，这里直接喂一个等价事件验证收尾
    ds._restore_paused_after_run(SimpleNamespace(job_id=job.id))
    assert job.is_paused is True
    assert job.id not in ds._pause_after_run


# ------------------------------------------------------------ 任务定位


def test_resolve_job_by_unique_name(controller):
    controller.add_job(_noop, "探针", "interval", seconds=60)

    resolved, name = _ds().resolve_job("探针")

    assert resolved.service == PROBE
    assert name == "探针"


def test_resolve_job_accepts_service_qualifier(controller):
    controller.add_job(_noop, "探针", "interval", seconds=60)

    for token in (f"{PROBE}:探针", f"{PROBE}：探针"):
        resolved, name = _ds().resolve_job(token)
        assert resolved.service == PROBE
        assert name == "探针"


def test_resolve_job_rejects_ambiguous_name(controller):
    controller.add_job(_noop, "同名", "interval", seconds=60)
    other = SchedulerController("__phase5_other__")
    other.add_job(_noop, "同名", "interval", seconds=60)
    try:
        with pytest.raises(LookupError) as exc_info:
            _ds().resolve_job("同名")
        assert "不唯一" in str(exc_info.value)
    finally:
        _drop("__phase5_other__")


def test_resolve_job_unknown(controller):
    with pytest.raises(LookupError):
        _ds().resolve_job("不存在")
    with pytest.raises(LookupError):
        _ds().resolve_job("")


# ------------------------------------------------------------ 服务注册


def test_admin_service_registered():
    import nonebot

    from ATRI.system.scheduler_admin import plugin

    info = plugin.get_info()

    assert "ATRI.system.scheduler_admin" in {
        loaded.module_name for loaded in nonebot.get_loaded_plugins()
    }
    assert plugin.service == "调度管理"
    assert info.allow_switch is False
    assert info.permission == "Master"
    assert "调度管理" in ServiceTools.builtin_plugins
    assert {"任务列表", "任务暂停", "任务恢复", "任务执行"} <= set(info.cmd_list or {})
