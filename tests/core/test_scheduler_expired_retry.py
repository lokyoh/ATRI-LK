"""过期一次性任务的补发收口（R1）。

核心调度器以前只看「函数有没有抛异常」：``_send`` 正常返回就删记录。
可「平台明确失败」也是一种正常的返回——于是任务被当成已送达永久丢掉。
现在以函数返回 ``False`` 为「没送达、还能再试」的唯一信号。
"""

import asyncio
import sys
import types

import pytest


def _ds():
    from ATRI.scheduler import data_source

    return data_source


@pytest.fixture(autouse=True)
def _bot_online(monkeypatch):
    """``_run_expired`` 会等 bot 上线；测试里直接让 get_bots 返回非空。"""
    fake = types.SimpleNamespace(get_bots=lambda: {"1001": object()})
    monkeypatch.setitem(sys.modules, "nonebot", fake)


def _run(func, monkeypatch):
    ds = _ds()
    forgotten = []
    monkeypatch.setattr(
        ds, "_forget_job", lambda service, name: forgotten.append((service, name))
    )

    asyncio.run(ds._run_expired(func, {}, service="agent", name="agent:abc"))
    return forgotten


def test_confirmed_result_forgets_row(monkeypatch):
    async def delivered():
        return True

    assert _run(delivered, monkeypatch) == [("agent", "agent:abc")]


def test_none_result_is_treated_as_done(monkeypatch):
    async def legacy():
        return None

    assert _run(legacy, monkeypatch) == [("agent", "agent:abc")]


def test_false_result_keeps_row(monkeypatch):
    async def not_delivered():
        return False

    assert _run(not_delivered, monkeypatch) == []


def test_exception_keeps_row(monkeypatch):
    async def boom():
        raise RuntimeError("平台炸了")

    assert _run(boom, monkeypatch) == []
