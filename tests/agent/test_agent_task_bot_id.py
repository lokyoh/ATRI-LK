"""定时任务要记住「创建它的那个 bot」，空值不落库。

两个真实的坑：

1. ``FunctionCallingData.data`` 只是本次调用的参数 ``dict``，不是 ``ChatArgs``。
   旧代码用 ``getattr(self.data, "bot", None)`` 去取 bot，永远拿到 ``None``，
   于是每个任务的 ``bot_id`` 都是空串。到点只能随便挑一个 bot 发，
   发到不相关的群上就是「请求的资源不存在(用户/群已注销)」——而群其实好好的。
2. 空值不该写进任务 JSON。``"bot_id": ""`` 看起来像「记录了但是空」，
   会让人去查「为什么记了个空」，其实只是「没这个信息」。存的时候就没有这一项。
"""

import asyncio
import json

import pytest


def _task():
    from ATRI.system.agent.agent import task

    return task


def _fc():
    from ATRI.system.agent.agent import function_calling

    return function_calling


def _bot(self_id="3000000001"):
    class B:
        pass

    b = B()
    b.self_id = self_id
    return b


# ------------------------------------------- bot_id 取得到


def test_bot_id_comes_from_explicit_bot():
    """bot 必须是显式传进来的。"""
    fc = _fc()
    data = fc.FunctionCallingData("u", "c", None, {}, None, bot=_bot())

    assert data.bot_id == "3000000001"


def test_bot_id_empty_without_explicit_bot():
    """没传就是没传 —— 不能从参数字典里假想一个 bot 出来。"""
    fc = _fc()
    data = fc.FunctionCallingData("u", "c", None, {}, None)

    assert data.bot is None
    assert data.bot_id == ""


def test_bot_id_is_str_of_self_id():
    fc = _fc()

    assert (
        fc.FunctionCallingData("u", "c", None, {}, None, bot=_bot(123)).bot_id == "123"
    )


def test_call_wrapper_passes_bot_through():
    """``call`` 内部再包一层 FunctionCallingData 时不能把 bot 丢了。"""
    import inspect

    from ATRI.system.agent.agent.functions.chat import CallFunctionCalling

    assert "bot=data.bot" in inspect.getsource(CallFunctionCalling.call)


def test_thinking_passes_bot_to_do_action():
    """思考链路要把当前 bot 交给功能调用，否则上面全白搭。"""
    import inspect

    from ATRI.system.agent.brain import thinking

    source = inspect.getsource(thinking.ThinkingModel.do_action)

    assert "bot=None" in source
    assert "bot=args.bot" in inspect.getsource(thinking.ThinkingModel.thinking)


# ------------------------------------------- 空值不落库


def test_prune_drops_empty_strings():
    t = _task()

    assert t._prune({"a": 1, "bot_id": "", "user_id": None, "b": "x"}) == {
        "a": 1,
        "b": "x",
    }


def test_prune_keeps_zero_and_empty_containers():
    """``0`` 和 ``{}`` 是「有值」，只是恰好长得空。"""
    t = _task()

    assert t._prune({"run_at": 0, "spec": {}, "chat_id": ""}) == {
        "run_at": 0,
        "spec": {},
    }


def _capture(monkeypatch):
    """截住 ``_register``，只关心交给它的任务长什么样。"""
    t = _task()
    seen = {}

    async def fake_register(task):
        seen.update(task)
        return True

    monkeypatch.setattr(t, "_register", fake_register)
    return seen


def test_create_once_requires_a_destination(monkeypatch):
    """没有去向就不准创建：到点不知道该用哪个 bot 发。"""
    t = _task()
    seen = _capture(monkeypatch)

    with pytest.raises(ValueError):
        asyncio.run(t.create_once("100000001", "起床", 60, bot_id=""))

    assert seen == {}, "被拒绝的任务不该走到 _register"


def test_create_once_records_bot_when_known(monkeypatch):
    t = _task()
    seen = _capture(monkeypatch)

    asyncio.run(t.create_once("100000001", "起床", 60, bot_id="3000000001"))

    assert seen["bot_id"] == "3000000001"


def test_create_recurring_requires_a_destination(monkeypatch):
    t = _task()
    seen = _capture(monkeypatch)

    with pytest.raises(ValueError):
        asyncio.run(
            t.create_recurring(
                "100000001",
                "早安",
                kind="cron",
                spec={"hour": 8, "minute": 0},
                bot_id="",
            )
        )

    assert seen == {}


def test_create_recurring_omits_empty_user(monkeypatch):
    t = _task()
    seen = _capture(monkeypatch)

    asyncio.run(
        t.create_recurring(
            "100000001",
            "早安",
            kind="cron",
            spec={"hour": 8, "minute": 0},
            bot_id="3000000001",
            user_id="",
        )
    )

    assert seen["bot_id"] == "3000000001"
    assert "user_id" not in seen


def _row(payload, name="agent:abc", trigger="date", key="ATRI:agent:abc"):
    class Row:
        pass

    row = Row()
    row.key = key
    row.trigger_args = "{}"
    row.job_kwargs = json.dumps(payload, ensure_ascii=False)
    row.name = name
    row.trigger = trigger
    row.created_at = 1700000000
    return row


def test_row_to_task_does_not_invent_empty_bot_id():
    t = _task()
    task = t._row_to_task(_row({"task": {"id": "abc", "bot_id": ""}}))

    assert "bot_id" not in task


def test_row_to_task_keeps_real_bot_id():
    t = _task()
    task = t._row_to_task(_row({"task": {"id": "abc", "bot_id": "3000000001"}}))

    assert task["bot_id"] == "3000000001"


def test_pruned_task_survives_a_write_read_roundtrip():
    """prune 之后 ``_send`` 还能正常读——不能把「没记」变成 KeyError。"""
    t = _task()
    task = t._prune(
        {
            "id": "abc",
            "name": "提醒",
            "kind": "once",
            "run_at": 1_700_000_000,
            "chat_id": "100000001",
            "message": "起床",
            "created_at": 1_700_000_000,
            "bot_id": "",
        }
    )
    row = _row({"task": task})
    back = t._row_to_task(row)

    assert back["chat_id"] == "100000001"
    assert back.get("bot_id", "") == ""


# --------------------------------------- 库里旧行也要清干净


def _fake_table(monkeypatch, calls):
    from ATRI.scheduler import model

    class Q:
        def __init__(self, key):
            self.key = key

        async def update(self, **fields):
            calls.append(("update", self.key, fields))

        async def delete(self):
            calls.append(("delete", self.key, {}))

    class FakeModel:
        @staticmethod
        def filter(**kwargs):
            return Q(kwargs.get("key"))

    monkeypatch.setattr(model, "SchedulerTask", FakeModel)


def test_clean_stored_tasks_drops_rows_without_destination(monkeypatch):
    """没有 bot_id 的旧任务直接删：它没有去向，到点也不准调用。"""
    t = _task()
    rows = [_row({"task": {"id": "abc", "bot_id": "", "user_id": ""}})]

    async def fake_load():
        return rows

    monkeypatch.setattr(t, "_load_rows", fake_load)
    calls = []
    _fake_table(monkeypatch, calls)

    assert asyncio.run(t._clean_stored_tasks()) == 1
    assert [c[0] for c in calls] == ["delete"]
    assert calls[0][1] == "ATRI:agent:abc"


def test_clean_stored_tasks_rewrites_the_rest(monkeypatch):
    """带去向的旧行只抹空值，不能误删。"""
    t = _task()
    rows = [
        _row(
            {
                "task": {
                    "id": "abc",
                    "bot_id": "3000000001",
                    "user_id": "",
                }
            }
        )
    ]

    async def fake_load():
        return rows

    monkeypatch.setattr(t, "_load_rows", fake_load)
    calls = []
    _fake_table(monkeypatch, calls)

    assert asyncio.run(t._clean_stored_tasks()) == 1
    assert [c[0] for c in calls] == ["update"]
    stored = json.loads(calls[0][2]["job_kwargs"])
    assert "user_id" not in stored["task"]
    assert stored["task"]["bot_id"] == "3000000001"


def test_clean_stored_tasks_survives_broken_json(monkeypatch):
    t = _task()
    row = _row({})
    row.job_kwargs = "{不是 json"

    async def fake_load():
        return [row]

    monkeypatch.setattr(t, "_load_rows", fake_load)
    calls = []
    _fake_table(monkeypatch, calls)

    assert asyncio.run(t._clean_stored_tasks()) == 0


# --------------------------------------- 老任务按群列表挑 bot


def _no_bots(monkeypatch):
    t = _task()

    async def fake_wait():
        raise AssertionError("没有去向的任务不该去等 bot，更不该发")

    monkeypatch.setattr(t, "_wait_for_bots", fake_wait)


def test_send_refuses_task_without_destination(monkeypatch):
    """没 bot_id 的任务一律不准调用，并当场作废。"""
    t = _task()
    _no_bots(monkeypatch)
    dropped = []

    async def fake_unregister(task_id):
        dropped.append(task_id)

    monkeypatch.setattr(t, "_unregister", fake_unregister)

    asyncio.run(
        t._send(
            {
                "id": "abc123",
                "name": "提醒",
                "kind": "once",
                "chat_id": "100000001",
                "message": "起床",
            }
        )
    )

    assert dropped == ["abc123"]


def test_send_does_not_guess_a_bot(monkeypatch):
    """没有任何「按群列表挑一个 bot」的兜底路径了。"""
    import inspect

    source = inspect.getsource(_task())

    assert "_pick_bot_with_chat" not in source
    assert "bot = bots[0]" not in source


@pytest.mark.parametrize("name", ["_prune", "_unregister"])
def test_helpers_exist(name):
    assert hasattr(_task(), name)
