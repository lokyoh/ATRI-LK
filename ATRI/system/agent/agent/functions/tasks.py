"""定时任务：排任务、看任务、撤任务。"""

from typing import ClassVar

from ...utils import log
from ..function_calling import (
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
)
from ..function_permission import FunctionScope, PermissionLevel, PermissionResolver


class ScheduleTaskFunctionCalling(FunctionCalling):
    function_name = "remind"
    aliases = ("schedule_task",)
    scope = FunctionScope.CHAT
    side_effect = True
    description = (
        "给自己安排一个定时任务：到点时会**重新唤起你自己的思考**，"
        "由那一刻的你来决定说什么。\n"
        "适用场景：答应别人「十分钟后提醒你」、约定「明早八点叫我」、"
        "或你想在某个时间点做点什么。\n"
        "message 写的是**提醒内容**（到点时会看到的提示），不是提前写死的台词——"
        "比如「提醒主人喝水」，而不是「主人该喝水了哦」。"
        "这样到点说话时你能结合当时的心情与上下文。\n"
        "任务会在机器人重启后自动恢复，所以答应了就不会丢。\n"
        "提醒：不要凭空给自己定一堆任务，只在确实答应或确实需要时用。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="message",
            _type="str",
            description="到点时给**你自己**看的提醒内容，如「提醒主人喝水」"
            "「该说早安了」。不要写成要直接发出去的台词",
        ),
        FunctionCallingArg(
            name="minutes",
            _type="float",
            description="多少分钟后触发（用于一次性提醒，如 10 表示十分钟后）。"
            "与 hour 二选一",
        ),
        FunctionCallingArg(
            name="hour",
            _type="int",
            description="每天几点触发（24 小时制，0-23）。用于「每天早上八点」"
            "这类周期性约定。与 minutes 二选一",
        ),
        FunctionCallingArg(
            name="minute",
            _type="int",
            description="配合 hour 使用，几点几分，默认 0",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from . import task as task_mod

        message = str(data.data.get("message") or "").strip()
        if not message:
            return "缺少 message：要说的话不能为空"

        minutes = data.data.get("minutes")
        hour = data.data.get("hour")
        minute = data.data.get("minute")
        # 存**有效等级**（已应用个人 downgrade_to），不是原始 ctx.level：
        # 否则被降权的主人创建任务后，到点 from_chat_args 会按 is_master_user
        # 复核回 master，绕过降级。
        level = PermissionResolver.effective_level(data.permission).value

        try:
            if hour is not None:
                h = int(hour)
                m = int(minute or 0)
                if not (0 <= h <= 23 and 0 <= m <= 59):
                    return "hour 需要在 0-23，minute 需要在 0-59"
                task_id = await task_mod.create_recurring(
                    data.chat_id,
                    message,
                    kind="cron",
                    spec={"hour": h, "minute": m},
                    bot_id=data.bot_id,
                    user_id=data.sender_id,
                    level=level,
                    group_id=data.permission.group_id,
                )
                return (
                    f"已安排：每天 {h:02d}:{m:02d} 提醒你「{message}」（id: {task_id}）"
                )

            if minutes is None:
                return "需要给出 minutes（多少分钟后）或 hour（每天几点）"

            delay = float(minutes) * 60
            task_id = await task_mod.create_once(
                data.chat_id,
                message,
                delay,
                bot_id=data.bot_id,
                user_id=data.sender_id,
                level=level,
                group_id=data.permission.group_id,
            )
            return f"已安排：{float(minutes):.0f} 分钟后提醒你「{message}」（id: {task_id}）"
        except ValueError as exc:
            return f"安排失败：{exc}"
        except Exception as exc:
            log.warning(f"安排定时任务失败：{exc}")
            return "安排失败，请稍后再试"


class ListTasksFunctionCalling(FunctionCalling):
    function_name = "tasks"
    aliases = ("list_tasks",)
    scope = FunctionScope.CHAT
    description = "查看当前会话里你已经安排、但还没执行完的定时任务。"
    args: ClassVar[list[FunctionCallingArg]] = []

    @staticmethod
    async def call(data: FunctionCallingData):
        from . import task as task_mod

        tasks = await task_mod.list_tasks(data.chat_id, data.bot_id)
        # 普通用户只能看到自己委托的任务；管理 / 主人看整个会话。
        # 用求值后的有效等级，个人 downgrade_to 不能绕过这里。
        effective = PermissionResolver.check(
            "tasks", data.permission, record=False
        ).level
        if effective is PermissionLevel.USER:
            tasks = [
                t for t in tasks if str(t.get("user_id") or "") == str(data.sender_id)
            ]
        if not tasks:
            return "这个会话目前没有定时任务"
        return "当前任务：\n" + "\n".join(task_mod.describe(t) for t in tasks)


class CancelTaskFunctionCalling(FunctionCalling):
    function_name = "untask"
    aliases = ("cancel_task",)
    scope = FunctionScope.CHAT
    side_effect = True
    description = "取消一个自己安排的定时任务。任务 id 可先用 tasks 查看。"
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(name="task_id", _type="str", description="要取消的任务 id")
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from . import task as task_mod

        task_id = str(data.data.get("task_id") or "").strip()
        if not task_id:
            return "缺少 task_id"
        if await task_mod.cancel(task_id, data.chat_id, data.bot_id):
            return f"已取消任务 {task_id}"
        return f"没找到任务 {task_id}（可能已执行完或不属于这个会话）"
