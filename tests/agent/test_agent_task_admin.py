"""定时任务管理指令：只管**本机器人**的任务，权限只给 master。

同一个群里可能同时跑着好几个 bot（共用一份任务库）。任务是谁安排的，
就只有谁有权看、有权取消——拿群号去匹配「所有机器人的任务」会让 A 机器人的
指令删掉 B 机器人答应的提醒，那是最不该发生的事。

指令（`/agent.` 前缀由服务的 main_cmd 决定）：
- `任务列表`：只列本机器人安排的
- `取消任务 <id>`：支持唯一前缀；别的机器人的任务一律当作不存在
- `清空任务`：只清本机器人的
"""

import asyncio
import json

import pytest

SELF_ID = "3000000001"
OTHER_ID = "1234567890"
CHAT = "100000001"


def _svc():
    from ATRI.system.agent import service

    return service


def _task():
    from ATRI.system.agent.agent import task

    return task


class Finished(Exception):  # noqa: N818
    """``matcher.finish`` 的替身：记下文本再中断。"""


@pytest.fixture
def said(monkeypatch):
    from nonebot.matcher import Matcher

    box = []

    async def fake_finish(cls, message=None, **kwargs):
        box.append("" if message is None else str(message))
        raise Finished

    monkeypatch.setattr(Matcher, "finish", classmethod(fake_finish))
    return box


class FakeBot:
    def __init__(self, self_id=SELF_ID):
        self.self_id = self_id


class FakeEvent:
    def __init__(self, group_id=CHAT):
        if group_id is not None:
            self.group_id = group_id


class FakeArgs:
    def __init__(self, text=""):
        self.text = text

    def extract_plain_text(self):
        return self.text


def _row(task, name="agent:abc"):
    class Row:
        pass

    row = Row()
    row.key = f"ATRI:{name}"
    row.trigger_args = (
        json.dumps({"run_date": "2030-01-01T00:00:00"})
        if task.get("kind") == "once"
        else "{}"
    )
    row.job_kwargs = json.dumps({"task": task}, ensure_ascii=False)
    row.name = name
    row.trigger = task.get("kind", "date")
    row.created_at = task.get("created_at", 1700000000)
    return row


def _task_dict(task_id, bot_id, *, message="提醒起床", user_id="2000000001"):
    return {
        "id": task_id,
        "name": message,
        "kind": "once",
        "run_at": 4102444800,  # 2100 年，永远「还有很久」
        "chat_id": CHAT,
        "message": message,
        "created_at": 1700000000,
        "bot_id": bot_id,
        "user_id": user_id,
    }


def _patch_rows(monkeypatch, tasks):
    t = _task()

    async def fake_load():
        return [_row(task) for task in tasks]

    monkeypatch.setattr(t, "_load_rows", fake_load)


def _run(coro):
    try:
        return asyncio.run(coro)
    except Finished:
        return None


# --------------------------------------------------- 只看得到自己的任务


def test_list_only_shows_own_tasks(monkeypatch, said):
    _patch_rows(
        monkeypatch,
        [
            _task_dict("mine00000001", SELF_ID),
            _task_dict("other0000001", OTHER_ID),
        ],
    )
    svc = _svc()

    _run(svc.cmd_list_tasks(FakeBot(), FakeEvent()))

    text = said[0]
    assert "mine00000001" in text
    assert "other0000001" not in text
    assert "另有 1 个不是我安排的" in text


def test_list_reports_nothing_of_my_own(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("other0000001", OTHER_ID)])
    svc = _svc()

    _run(svc.cmd_list_tasks(FakeBot(), FakeEvent()))

    assert "没有定时任务" in said[0]
    assert "另有 1 个不是我安排的" in said[0]


def test_list_is_empty_and_quiet(monkeypatch, said):
    _patch_rows(monkeypatch, [])
    svc = _svc()

    _run(svc.cmd_list_tasks(FakeBot(), FakeEvent()))

    assert said[0] == f"本会话里我（{SELF_ID}）没有定时任务"


def test_list_refuses_private_chat(monkeypatch, said):
    _patch_rows(monkeypatch, [])
    svc = _svc()

    _run(svc.cmd_list_tasks(FakeBot(), FakeEvent(group_id=None)))

    assert "私聊" in said[0]


def test_list_shows_hint_for_next_step(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("mine00000001", SELF_ID)])
    svc = _svc()

    _run(svc.cmd_list_tasks(FakeBot(), FakeEvent()))

    assert "agent.取消任务" in said[0]
    assert "agent.清空任务" in said[0]


def test_list_line_has_time_kind_requester(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("mine00000001", SELF_ID)])
    svc = _svc()

    _run(svc.cmd_list_tasks(FakeBot(), FakeEvent()))

    line = next(x for x in said[0].splitlines() if "mine00000001" in x)
    assert "一次性" in line
    assert "委托人 2000000001" in line
    assert "提醒起床" in line


# --------------------------------------------------- 取消：只认自己的


def test_cancel_by_exact_id(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("mine00000001", SELF_ID)])
    svc = _svc()

    _run(svc.cmd_cancel_task(FakeBot(), FakeEvent(), FakeArgs("mine00000001")))

    assert "已取消 mine00000001" in said[0]


def test_cancel_by_unique_prefix(monkeypatch, said):
    _patch_rows(
        monkeypatch,
        [
            _task_dict("mine00000001", SELF_ID),
            _task_dict("mine00000002", SELF_ID),
        ],
    )
    svc = _svc()

    _run(svc.cmd_cancel_task(FakeBot(), FakeEvent(), FakeArgs("mine00000001")))

    assert "已取消 mine00000001" in said[0]


def test_cancel_refuses_ambiguous_prefix(monkeypatch, said):
    _patch_rows(
        monkeypatch,
        [
            _task_dict("abc000000001", SELF_ID),
            _task_dict("abc000000002", SELF_ID),
        ],
    )
    svc = _svc()

    _run(svc.cmd_cancel_task(FakeBot(), FakeEvent(), FakeArgs("abc")))

    assert "有好几个" in said[0]
    assert "abc000000001" in said[0] and "abc000000002" in said[0]


def test_cannot_cancel_another_bots_task(monkeypatch, said):
    """这是这条指令最重要的边界：别人的任务，连「存在」都不该知道。"""
    _patch_rows(monkeypatch, [_task_dict("other0000001", OTHER_ID)])
    svc = _svc()

    _run(svc.cmd_cancel_task(FakeBot(), FakeEvent(), FakeArgs("other0000001")))

    assert "没有 id 是 other0000001 的任务" in said[0]


def test_cancel_unknown_id(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("mine00000001", SELF_ID)])
    svc = _svc()

    _run(svc.cmd_cancel_task(FakeBot(), FakeEvent(), FakeArgs("nope")))

    assert "没有 id 是 nope 的任务" in said[0]


def test_cancel_needs_id(monkeypatch, said):
    _patch_rows(monkeypatch, [])
    svc = _svc()

    _run(svc.cmd_cancel_task(FakeBot(), FakeEvent(), FakeArgs("  ")))

    assert "要取消哪个任务" in said[0]


def test_cancel_refuses_private_chat(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("mine00000001", SELF_ID)])
    svc = _svc()

    _run(
        svc.cmd_cancel_task(
            FakeBot(), FakeEvent(group_id=None), FakeArgs("mine00000001")
        )
    )

    assert "私聊" in said[0]


def test_cancel_task_scoping_in_task_module(monkeypatch):
    """底层的 cancel 自己也要认 bot_id，不能只靠指令层过滤。"""
    t = _task()
    _patch_rows(monkeypatch, [_task_dict("other0000001", OTHER_ID)])

    assert asyncio.run(t.cancel("other0000001", CHAT, SELF_ID)) is False
    assert asyncio.run(t.cancel("other0000001", CHAT, OTHER_ID)) is True


# --------------------------------------------------- 清空：只清自己的


def test_clear_only_clears_own_tasks(monkeypatch, said):
    t = _task()
    tasks = [
        _task_dict("mine00000001", SELF_ID),
        _task_dict("mine00000002", SELF_ID),
        _task_dict("other0000001", OTHER_ID),
    ]
    _patch_rows(monkeypatch, tasks)
    cancelled = []

    async def fake_cancel(task_id, chat_id=None, bot_id=None):
        cancelled.append((task_id, bot_id))
        return True

    monkeypatch.setattr(t, "cancel", fake_cancel)
    svc = _svc()

    _run(svc.cmd_clear_tasks(FakeBot(), FakeEvent()))

    assert cancelled == [("mine00000001", SELF_ID), ("mine00000002", SELF_ID)]
    assert "2 个" in said[0]


def test_clear_with_nothing_to_do(monkeypatch, said):
    _patch_rows(monkeypatch, [_task_dict("other0000001", OTHER_ID)])
    svc = _svc()

    _run(svc.cmd_clear_tasks(FakeBot(), FakeEvent()))

    assert "没有我的定时任务" in said[0]


# ------------------------------------------------------------ 权限


def test_service_permission_is_master():
    from ATRI.permission import MASTER

    assert _svc().plugin._permission is MASTER


def test_every_command_declares_master():
    import inspect

    source = inspect.getsource(_svc())

    assert source.count("permission=MASTER") >= 3


# --------------------------------------------------- 指令真的能触发


def _prefix_of(text: str):
    """走一遍 nonebot 的指令解析，确认这个写法真的能被识别。"""
    from nonebot.adapters.onebot.v11 import Message
    from nonebot.consts import CMD_KEY
    from nonebot.rule import TrieRule

    class FakeMessageEvent:
        def get_type(self):
            return "message"

        def get_message(self):
            return Message(text)

    return TrieRule.get_value(None, FakeMessageEvent(), {}).get(CMD_KEY)


def _start() -> str:
    """nonebot 实际用的指令前缀（Trie 是按它注册的）。"""
    from nonebot import get_driver

    starts = get_driver().config.command_start
    return sorted(starts, key=len)[-1] if starts else ""


def test_commands_are_registered_in_the_trie():
    _svc()
    start = _start()
    for cmd in ("agent.任务列表", "agent.取消任务", "agent.清空任务"):
        assert _prefix_of(f"{start}{cmd}") == (cmd,), cmd


def test_list_alias_is_registered():
    _svc()

    assert _prefix_of(f"{_start()}agent.定时任务") == ("agent.定时任务",)


def test_command_accepts_an_argument():
    _svc()

    assert _prefix_of(f"{_start()}agent.取消任务 abc123") == ("agent.取消任务",)


# ------------------------------------------------------- describe_line


def test_describe_line_truncates_long_openid():
    """QQ 官方的 user_id 是几十个字符，整条列出来会撑爆一行。"""
    t = _task()
    line = t.describe_line(
        {
            "id": "abc123",
            "kind": "cron",
            "spec": {"hour": 8, "minute": 0},
            "message": "该说早安了",
            "user_id": "ROBOT1.0_abcdefghijklmnopqrstuvwxyz0123456789",
        }
    )

    assert "每天 08:00" in line
    assert "…" in line
    assert "ROBOT1.0_abcdefghijklmnopqrstuvwxyz0123456789" not in line


def test_describe_line_without_user():
    t = _task()
    line = t.describe_line({"id": "abc123", "kind": "once", "run_at": 0})

    assert "委托人" not in line
