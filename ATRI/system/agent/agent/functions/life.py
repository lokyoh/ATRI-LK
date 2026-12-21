"""生活：日程、穿搭、家、位置与临时前往。"""

import datetime
from typing import ClassVar

from ATRI.utils.datetime import now

from ...llm import llm_manager
from ...utils import log
from ..function_calling import (
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
)
from ..function_permission import FunctionScope
from ..function_shared import _as_bool


class PlanFunctionCalling(FunctionCalling):
    function_name = "plan"
    scope = FunctionScope.CHAT
    returns_data = True
    side_effect = True
    parallel_safe = False
    description = (
        "查看、填入或清空某一天的日程。默认今天，也可以用 date 安排几天后的日子。\n"
        "action=show：读那天的完整安排（固定作息 + 已填入的活动）。\n"
        "action=fill：按 hint 用日程模型填入活动，会自动补「前往/回到」；"
        "新填入会覆盖旧填入，但不会覆盖睡觉、吃饭等固定作息。\n"
        "action=clear：只清空那天填入的活动，保留固定作息。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="action",
            _type="str",
            description="show / fill / clear，默认 show",
        ),
        FunctionCallingArg(
            name="date",
            _type="str",
            description=(
                "(可选) 要操作的日期：YYYY-MM-DD 或 今天/明天/后天/大后天，默认今天"
            ),
        ),
        FunctionCallingArg(
            name="start",
            _type="str",
            description="(可选)只替换这个时间点之后的旧安排，如 13:00",
        ),
        FunctionCallingArg(
            name="end",
            _type="str",
            description="(可选)只替换到这个时间点为止的旧安排",
        ),
        FunctionCallingArg(
            name="hint",
            _type="str",
            description="(fill) 你想怎么安排那天，例如「下午想去海边，晚饭前回家」",
        ),
        FunctionCallingArg(
            name="truncate_after",
            _type="bool",
            description="(fill) 为 true 时清掉新计划之后的旧填入条目",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..life import get_life_system
        from ..life.model import format_time, get_now_date, parse_date

        life = get_life_system()
        action = str(data.data.get("action") or "show").strip().lower()
        try:
            target = parse_date(str(data.data.get("date") or "").strip())
        except ValueError as exc:
            return str(exc)
        label = "今天" if target == get_now_date() else target
        if action == "show":
            entries = life.plan(target)
            if not entries:
                return f"{label}还没有安排。"
            from ..life import describe_entries

            return describe_entries(entries)

        if action == "clear":
            removed = life.clear(target)
            return (
                f"已清空{label}填入的活动，固定作息保留。"
                if removed
                else f"{label}本来就没有填入的活动。"
            )

        if action != "fill":
            return f"未知的 action：{action}，可用 show / fill / clear"

        hint = str(data.data.get("hint") or "").strip()
        if not hint:
            return "请用 hint 说明你想怎么安排"

        from ..life.system import extract_json
        from ..role import ATRI

        if not llm_manager.has_slot("schedule"):
            return "未配置日程模型，无法填入日程"

        moment = now()
        plan_date = target
        is_today = plan_date == get_now_date(moment)
        current_time = format_time(moment.hour * 60 + moment.minute)
        routine = life.routine()
        state = life.location(plan_date)
        current = life.schedule_summary(plan_date, limit=2000)
        home = life.home_summary()
        weekday = "一二三四五六日"[
            datetime.datetime.strptime(plan_date, "%Y-%m-%d").weekday()
        ]
        ahead = (
            datetime.datetime.strptime(plan_date, "%Y-%m-%d").date() - moment.date()
        ).days
        when = {1: "明天", 2: "后天"}.get(ahead, f"{ahead} 天后")
        if is_today:
            time_context = (
                f"计划日期：{plan_date}；当前时间：{current_time}。"
                "只安排当前时间之后尚未结束的活动；正在进行的活动从当前时间开始，"
                "不要输出已经结束的安排。\n"
            )
        elif ahead > 0:
            time_context = (
                f"计划日期：{plan_date}（星期{weekday}，{when}）；"
                "那天还没到，按整天安排，不用管现在几点。\n"
            )
        else:
            time_context = (
                f"计划日期：{plan_date}（星期{weekday}）；"
                "那天已经过去，按整天补记，不用管现在几点。\n"
            )
        prompt = (
            f"为亚托莉往{plan_date}这一天的日程里补几条安排。只写她真正想做的那几件事，"
            "不要排出完整的一天：固定作息已经排好了，空着的时段她自然会待着。\n"
            + time_context
            + f"角色：{ATRI.get_role_prompt()}\n"
            + "固定作息（已排好，不用重复写；被填到同一时段时骨架会让位）：\n"
            + "\n".join(
                f"- {slot.start.strftime('%H:%M')}-{slot.end.strftime('%H:%M')} "
                f"{slot.place}：{slot.activity}"
                for slot in routine.slots
            )
            + "\n"
            + (f"现在的位置：{state.describe()}\n" if is_today else "")
            + f"现有安排：\n{current or '无'}\n"
            + f"家的位置与周边：{home or '无'}\n"
            + f"她这次的想法：{hint}\n"
            + '只输出 JSON：{"entries": [...]}，想安排几件就写几条，不用凑数、也不用压缩。\n'
            + "- start / end 只写 HH:MM（如 09:00、16:30），不要带日期；当天结束写 24:00。\n"
            + "- 待在某地写 kind=stay 加 place；换地点单独写一条 kind=travel 加 from/to，"
            + "出门后一定要有回家那条。\n"
            + "- 不必首尾相接，也不必覆盖全天；每条 activity 不超过 60 字。\n"
            + "- 不要复述固定作息里的睡觉、起床、三餐，除非她这次真要改这几段。"
        )
        try:
            response = await llm_manager.call_agent(
                "schedule", prompt, "Agent-日程填入", app_id="schedule"
            )
            payload = extract_json(response.content)
        except Exception as exc:
            log.warning(f"日程填入模型调用失败：{exc}")
            return "日程模型没有给出可用的安排，已保留原日程"

        entries, issues = life.parse_entries(payload)
        if not entries:
            return "日程格式有问题：" + ("；".join(issues) or "没有解析出条目")
        result = life.fill_schedule(
            entries,
            date=plan_date,
            start=str(data.data.get("start") or ""),
            end=str(data.data.get("end") or ""),
            truncate_after=_as_bool(data.data.get("truncate_after")),
        )
        if not result.ok:
            return f"日程没有更新：{result.message}"
        if not life.outfit(plan_date).day and not life.outfit(plan_date).night:
            await life.generate_outfit(
                date=plan_date,
                activities=result.message,
                place=life.location(plan_date).place,
            )
        if issues:
            return result.message + "\n- 跳过：" + "；".join(issues)
        return result.message


class WearFunctionCalling(FunctionCalling):
    function_name = "wear"
    scope = FunctionScope.CHAT
    returns_data = True
    side_effect = True
    parallel_safe = False
    description = (
        "查看或更换你今天的穿搭。白天与晚上是两套：晚上是回家后的居家服/睡衣。"
        "action=show 读当前穿搭；generate 让穿搭模型按今天的活动生成；"
        "set 手动指定其中一套。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="action",
            _type="str",
            description="show / generate / set，默认 show",
        ),
        FunctionCallingArg(
            name="period",
            _type="str",
            description="(set) day 或 night",
        ),
        FunctionCallingArg(
            name="text",
            _type="str",
            description="(set) 这套穿搭的内容，最多 120 字",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..life import get_life_system

        life = get_life_system()
        action = str(data.data.get("action") or "show").strip().lower()
        if action == "show":
            return life.outfits.describe()
        if action == "generate":
            ok, message = await life.generate_outfit(
                activities=life.schedule_summary(),
                place=life.location().place,
            )
            return message
        if action == "set":
            period = str(data.data.get("period") or "day").strip().lower()
            if period not in {"day", "night"}:
                return "period 只能是 day 或 night"
            text = str(data.data.get("text") or "").strip()
            if not text:
                return "请提供要设置的穿搭内容"
            life.set_outfit(period, text)
            label = "白天" if period == "day" else "晚上"
            return f"{label}穿搭已更新：{text}"
        return f"未知的 action：{action}，可用 show / generate / set"


class HomeFunctionCalling(FunctionCalling):
    function_name = "home"
    scope = FunctionScope.CHAT
    returns_data = True
    side_effect = True
    parallel_safe = False
    description = (
        "查看或修改你的家。章节固定为位置、房间、周边、容器、习惯。\n"
        "show 读整篇或某一节；edit / add 只需要说清楚想怎么改，由家模型按格式写好，"
        "add 是在原有内容后面追加；每次写入都会自动备份。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="action",
            _type="str",
            description="show / edit / add，默认 show",
        ),
        FunctionCallingArg(
            name="section",
            _type="str",
            description="(show/edit/add) 章节名，如「客厅」「衣柜」「习惯」",
        ),
        FunctionCallingArg(
            name="content",
            _type="str",
            description="(edit/add) 想怎么改，用自然语言说即可",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..life import get_life_system

        store = get_life_system().home()
        action = str(data.data.get("action") or "show").strip().lower()
        section = str(data.data.get("section") or "").strip()
        content = str(data.data.get("content") or "").strip()
        if action == "show":
            return store.show(section)
        if action in {"edit", "add"}:
            if not section or not content:
                return f"{action} 需要 section 与 content（content 写你想怎么改，不必写格式）"
            return await store.rewrite(section, content, append=action == "add")
        return f"未知的 action：{action}，可用 show / edit / add"


class WhereFunctionCalling(FunctionCalling):
    function_name = "where"
    scope = FunctionScope.CHAT
    description = "查看你现在在哪里、正在做什么、什么时候离开。"
    args: ClassVar[list[FunctionCallingArg]] = []

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..life import get_life_system

        return get_life_system().location().describe()


class GoFunctionCalling(FunctionCalling):
    function_name = "go"
    scope = FunctionScope.CHAT
    returns_data = True
    side_effect = True
    parallel_safe = False
    description = (
        "现在就出发去某个地方。会截断当前安排，插入一段路程与目的地的停留；"
        "适合「主人现在叫我过去」「临时想出门」这种不等原计划的场景。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(name="place", _type="str", description="目的地"),
        FunctionCallingArg(
            name="minutes",
            _type="int",
            description="(可选)路程分钟数，默认15，范围5-45",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..life import get_life_system

        place = str(data.data.get("place") or "").strip()
        if not place:
            return "请提供目的地"
        try:
            minutes = int(data.data.get("minutes") or 0)
        except (TypeError, ValueError):
            minutes = 0
        result = get_life_system().go(place, minutes)
        return result.message if result.ok else f"没有出发：{result.message}"
