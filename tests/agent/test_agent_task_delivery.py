"""定时任务投递确认（R1）：不丢，也不重复。

三条验收路径：

- 模型这一轮没产消息（``sent_count == 0``）→ 算未送达，按上限重试；
- 平台明确返回失败 → 重试，并把 ``attempts`` 写进库，重启后接着算；
- 超时等无法确认 → 不重试（重发就是两条），一次性任务到此收口。

一次性任务只有在确认送达（或状态未知、无法再做得更好）后才删除；
确认失败的任务保留，交给下次启动继续。``_send`` 的返回值就是告诉补发
路径「这个任务要不要留着」。
"""

import asyncio

import pytest

from ATRI.adapter.channel import SendOutcome


def _task_mod():
    from ATRI.system.agent.agent import task

    return task


class FakeBot:
    self_id = "1001"


def _make_task(**kwargs):
    base = {
        "id": "abc123",
        "name": "提醒喝水",
        "kind": "once",
        "chat_id": "100000001",
        "message": "喝水",
        "bot_id": "1001",
    }
    base.update(kwargs)
    return base


def _run_send(task, outcomes, monkeypatch):
    mod = _task_mod()
    calls = []
    unregistered = []
    persisted = []

    async def fake_run_agent(*_args, **_kwargs):
        index = min(len(calls), len(outcomes) - 1)
        calls.append(index)
        return outcomes[index]

    async def fake_wait():
        return [FakeBot()]

    async def fake_unregister(task_id):
        unregistered.append(task_id)

    async def fake_persist(current):
        persisted.append(dict(current))

    monkeypatch.setattr(mod, "_run_agent", fake_run_agent)
    monkeypatch.setattr(mod, "_wait_for_bots", fake_wait)
    monkeypatch.setattr(mod, "_unregister", fake_unregister)
    monkeypatch.setattr(mod, "_persist_task", fake_persist)
    monkeypatch.setattr(mod, "DELIVERY_RETRY_DELAY", 0)

    settled = asyncio.run(mod._send(task))
    return calls, unregistered, persisted, settled


# ------------------------------------------------------------ 一次性任务


def test_sent_once_deletes_task(monkeypatch):
    task = _make_task()

    calls, unregistered, _, settled = _run_send(task, [SendOutcome.SENT], monkeypatch)

    assert calls == [0]
    assert unregistered == ["abc123"]
    assert settled is True
    assert "attempts" not in task


def test_not_sent_is_retried_then_succeeds(monkeypatch):
    task = _make_task()

    calls, unregistered, persisted, settled = _run_send(
        task, [SendOutcome.NOT_SENT, SendOutcome.SENT], monkeypatch
    )

    assert len(calls) == 2
    assert unregistered == ["abc123"]
    assert settled is True
    assert any(item.get("attempts") == 1 for item in persisted)
    assert "attempts" not in task


def test_all_attempts_fail_keeps_task(monkeypatch):
    task = _make_task()

    calls, unregistered, persisted, settled = _run_send(
        task, [SendOutcome.NOT_SENT], monkeypatch
    )

    assert len(calls) == _task_mod().MAX_DELIVERY_ATTEMPTS
    assert unregistered == []
    # 明确没送达：返回 False，补发路径据此保留库里的任务。
    assert settled is False
    assert task["attempts"] == _task_mod().MAX_DELIVERY_ATTEMPTS
    assert persisted[-1].get("attempts") == _task_mod().MAX_DELIVERY_ATTEMPTS


def test_attempt_limit_is_respected_on_next_start(monkeypatch):
    mod = _task_mod()
    task = _make_task(attempts=mod.MAX_DELIVERY_ATTEMPTS)

    calls, unregistered, _, settled = _run_send(
        task, [SendOutcome.NOT_SENT], monkeypatch
    )

    assert calls == []
    assert unregistered == ["abc123"]
    assert settled is True


def test_unknown_is_not_retried(monkeypatch):
    task = _make_task()

    calls, unregistered, _, settled = _run_send(
        task, [SendOutcome.UNKNOWN], monkeypatch
    )

    assert len(calls) == 1
    # 状态未知：不能重发，也不能让下次启动再发一遍。
    assert unregistered == ["abc123"]
    assert settled is True


def test_skipped_once_task_is_closed_without_retry(monkeypatch):
    task = _make_task()

    calls, unregistered, _, settled = _run_send(
        task, [SendOutcome.SKIPPED], monkeypatch
    )

    assert len(calls) == 1
    assert unregistered == ["abc123"]
    assert settled is True
    assert "attempts" not in task


def test_skipped_recurring_task_is_not_deleted(monkeypatch):
    task = _make_task(kind="interval")

    calls, unregistered, _, settled = _run_send(
        task, [SendOutcome.SKIPPED], monkeypatch
    )

    assert len(calls) == 1
    assert unregistered == []
    assert settled is True


def test_recurring_task_is_not_deleted(monkeypatch):
    task = _make_task(kind="interval")

    _, unregistered, _, settled = _run_send(task, [SendOutcome.SENT], monkeypatch)

    assert unregistered == []
    assert settled is True


def test_recurring_failure_keeps_job_and_does_not_burn_budget(monkeypatch):
    task = _make_task(kind="interval")

    calls, unregistered, persisted, settled = _run_send(
        task, [SendOutcome.NOT_SENT], monkeypatch
    )

    assert len(calls) == _task_mod().MAX_DELIVERY_ATTEMPTS
    assert unregistered == []
    assert settled is False
    # 周期任务每次到点都是新内容，不把这次的失败写进下一轮预算。
    assert persisted == []
    assert "attempts" not in task


def test_stale_attempts_on_recurring_task_are_ignored(monkeypatch):
    task = _make_task(kind="interval", attempts=99)

    calls, _, _, _ = _run_send(task, [SendOutcome.NOT_SENT], monkeypatch)

    assert len(calls) == _task_mod().MAX_DELIVERY_ATTEMPTS


def test_missing_target_drops_task(monkeypatch):
    task = _make_task(bot_id="")

    calls, unregistered, _, settled = _run_send(task, [SendOutcome.SENT], monkeypatch)

    assert calls == []
    assert unregistered == ["abc123"]
    assert settled is True


def test_no_online_bot_keeps_task_for_next_start(monkeypatch):
    mod = _task_mod()
    task = _make_task()
    unregistered = []

    async def no_bots():
        return []

    async def fake_unregister(task_id):
        unregistered.append(task_id)

    monkeypatch.setattr(mod, "_wait_for_bots", no_bots)
    monkeypatch.setattr(mod, "_unregister", fake_unregister)

    assert asyncio.run(mod._send(task)) is False
    assert unregistered == []


def test_gone_chat_drops_once_task(monkeypatch):
    from ATRI.system.agent.agent import sender

    mod = _task_mod()
    task = _make_task()
    unregistered = []
    sender.mark_chat_gone("100000001")

    async def fake_unregister(task_id):
        unregistered.append(task_id)

    monkeypatch.setattr(mod, "_unregister", fake_unregister)

    assert asyncio.run(mod._send(task)) is True
    assert unregistered == ["abc123"]


# ------------------------------------------------------------ Agent 返回什么


def _patch_sender(monkeypatch, sender):
    from ATRI.system.agent.agent import sender as sender_mod

    monkeypatch.setattr(sender_mod, "BotChatSender", lambda *_a, **_k: sender)
    return sender


def test_run_agent_reports_not_sent_when_nothing_was_spoken(monkeypatch):
    mod = _task_mod()
    sender = _patch_sender(monkeypatch, _FakeSender())
    monkeypatch.setattr(mod, "has_dialog_model", lambda: True)

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(mod, "run_agent_once", noop)

    assert asyncio.run(mod._run_agent("100000001", FakeBot(), "提醒")) is (
        SendOutcome.NOT_SENT
    )
    assert sender.sent_count == 0


def test_run_agent_reports_skipped_when_model_skips(monkeypatch):
    mod = _task_mod()
    sender = _patch_sender(monkeypatch, _FakeSender(skipped=True))
    monkeypatch.setattr(mod, "has_dialog_model", lambda: True)

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(mod, "run_agent_once", noop)

    assert asyncio.run(mod._run_agent("100000001", FakeBot(), "提醒")) is (
        SendOutcome.SKIPPED
    )
    assert sender.sent_count == 0


def test_run_agent_sent_wins_even_if_sender_was_marked_skipped(monkeypatch):
    mod = _task_mod()
    _patch_sender(monkeypatch, _FakeSender(sent=["喝水啦"], skipped=True))
    monkeypatch.setattr(mod, "has_dialog_model", lambda: True)

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(mod, "run_agent_once", noop)

    recorded = []
    from ATRI.system.agent.agent import history

    monkeypatch.setattr(
        history, "record_agent_speech", lambda chat_id, text: recorded.append(text)
    )

    assert asyncio.run(mod._run_agent("100000001", FakeBot(), "提醒")) is (
        SendOutcome.SENT
    )
    assert recorded == [["喝水啦"]]


def test_run_agent_reports_unknown_from_sender(monkeypatch):
    mod = _task_mod()
    sender = _patch_sender(monkeypatch, _FakeSender(outcome=SendOutcome.UNKNOWN))
    monkeypatch.setattr(mod, "has_dialog_model", lambda: True)

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(mod, "run_agent_once", noop)

    assert asyncio.run(mod._run_agent("100000001", FakeBot(), "提醒")) is (
        SendOutcome.UNKNOWN
    )
    assert sender.sent_count == 0


def test_run_agent_reports_sent_and_records_history(monkeypatch):
    mod = _task_mod()
    _patch_sender(monkeypatch, _FakeSender(sent=["喝水啦"]))
    monkeypatch.setattr(mod, "has_dialog_model", lambda: True)

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(mod, "run_agent_once", noop)

    recorded = []

    def fake_record(chat_id, text):
        recorded.append((chat_id, text))

    from ATRI.system.agent.agent import history

    monkeypatch.setattr(history, "record_agent_speech", fake_record)

    result = asyncio.run(mod._run_agent("100000001", FakeBot(), "提醒"))

    assert result is SendOutcome.SENT
    assert recorded == [("100000001", ["喝水啦"])]


def test_run_agent_skips_without_dialog_model(monkeypatch):
    mod = _task_mod()
    monkeypatch.setattr(mod, "has_dialog_model", lambda: False)

    called = []

    async def noop(*_args, **_kwargs):
        called.append(True)

    monkeypatch.setattr(mod, "run_agent_once", noop)

    assert asyncio.run(mod._run_agent("100000001", FakeBot(), "提醒")) is (
        SendOutcome.NOT_SENT
    )
    assert called == []


class _FakeSender:
    def __init__(self, *, sent=None, outcome=None, skipped=False):
        self.sent = list(sent or [])
        self.sent_count = len(self.sent)
        self.last_outcome = outcome
        self.skipped = skipped
        self.skip_reason = ""
        self.md_refs = []


@pytest.fixture(autouse=True)
def _clean_gone():
    from ATRI.system.agent.agent import sender

    sender.clear_chat_gone()
    yield
    sender.clear_chat_gone()
