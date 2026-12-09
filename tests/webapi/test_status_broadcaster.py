"""StatusBroadcaster 共享采样广播的回归用例。

把模块内的 get_system_status 替换为返回假快照的协程，
可脱离真实采集测试订阅、回放、自动退出行为。

类通过 fixture 延迟导入：conftest 的 session fixture load_atri() 要先跑，
ATRI.system.webapi 包链（require("plugin_store") 等）在收集期还不可导入。
"""

import asyncio

import pytest


@pytest.fixture
def broadcaster_cls():
    from ATRI.system.webapi.api.tabs.main.status_broadcaster import StatusBroadcaster

    return StatusBroadcaster


@pytest.fixture
def broadcaster_module():
    import ATRI.system.webapi.api.tabs.main.status_broadcaster as sb

    return sb


class FakeStatus:
    def __init__(self, payload: str = "{}"):
        self._payload = payload

    def json(self) -> str:
        return self._payload


def _patch_status(broadcaster_module, payload: str = "{}"):
    """把模块内采集函数替换为返回假快照的协程，返回恢复函数"""
    original = broadcaster_module.get_system_status

    async def fake_get():
        return FakeStatus(payload)

    broadcaster_module.get_system_status = fake_get

    def restore():
        broadcaster_module.get_system_status = original

    return restore


def _remove_all(broadcaster) -> None:
    for listener in tuple(broadcaster.listeners):
        broadcaster.remove_listener(listener)


async def test_listener_receives_snapshot_and_last_payload_updates(
    broadcaster_cls, broadcaster_module
):
    broadcaster = broadcaster_cls(interval=5)
    restore = _patch_status(broadcaster_module, '{"cpu": 1}')
    try:
        received: list[str] = []
        broadcaster.add_listener(received.append)
        # 首个订阅触发任务，立即采集一帧并广播
        await asyncio.sleep(0.05)
        assert received == ['{"cpu": 1}']
        assert broadcaster.last_payload == '{"cpu": 1}'
    finally:
        _remove_all(broadcaster)
        restore()


async def test_snapshot_replayed_to_new_listener(broadcaster_cls, broadcaster_module):
    # 小采样间隔：新订阅者在下一帧广播时收到数据
    broadcaster = broadcaster_cls(interval=0.05)
    restore = _patch_status(broadcaster_module, "{}")
    try:
        broadcaster.add_listener(lambda data: None)
        await asyncio.sleep(0.1)

        received: list[str] = []
        broadcaster.add_listener(received.append)
        await asyncio.sleep(0.15)
        # 新订阅者参与后续每一帧广播（帧数随定时器抖动，只验语义）
        assert received and all(item == "{}" for item in received)
    finally:
        _remove_all(broadcaster)
        restore()


async def test_all_listeners_gone_task_exits(broadcaster_cls, broadcaster_module):
    broadcaster = broadcaster_cls(interval=0.05)
    restore = _patch_status(broadcaster_module, "{}")
    try:
        broadcaster.add_listener(lambda data: None)
        await asyncio.sleep(0.1)
        assert broadcaster.last_payload == "{}"

        # 全部退订后采样任务被立即取消
        _remove_all(broadcaster)
        await asyncio.sleep(0.05)
        assert broadcaster._task is None or broadcaster._task.done()
    finally:
        _remove_all(broadcaster)
        restore()
