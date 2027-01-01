"""生活系统：固定作息、填入、位置、穿搭、家（计划 3.7）。"""

import asyncio
import datetime

from ATRI.system.agent.agent.life.model import (
    EntryKind,
    ScheduleEntry,
    get_now_date,
    parse_time,
)


def _clock(text: str) -> datetime.time:
    return parse_time(text)


def _entry(start, end, *, kind=EntryKind.STAY, place="家", activity="活动", **kwargs):
    return ScheduleEntry(
        start=_clock(start),
        end=_clock(end),
        kind=kind,
        place=place,
        activity=activity,
        **kwargs,
    )


def _life(tmp_path):
    from ATRI.system.agent.agent.life.system import LifeSystem

    life = LifeSystem(tmp_path / "life")
    life.ensure()
    return life


def _at(hour: int, minute: int = 0) -> datetime.datetime:
    from ATRI.utils.datetime import now as atri_now

    return atri_now().replace(hour=hour, minute=minute, second=0, microsecond=0)


# ------------------------------------------------------------ 固定作息


def _life_with_routine(tmp_path, rows: list[str]):
    """写一份用户 routine.md，返回对应的 LifeSystem。"""
    life_dir = tmp_path / "life"
    life_dir.mkdir(parents=True, exist_ok=True)
    body = "| 开始 | 结束 | 地点 | 活动 |\n|---|---|---|---|\n" + "".join(
        f"{row}\n" for row in rows
    )
    (life_dir / "routine.md").write_text(body, encoding="utf-8")
    return _life(tmp_path)


def test_routine_parses_builtin_table(tmp_path):
    life = _life(tmp_path)
    routine = life.routine()

    assert routine.slots, "内置 routine.md 必须有可解析的条目"
    assert any("睡觉" in slot.activity for slot in routine.slots)
    assert all(slot.source == "routine" for slot in routine.slots)


def test_routine_supports_cross_midnight(tmp_path):
    """用户自己写的跨午夜区间（23:00 → 02:00）仍要能解析。"""
    from ATRI.system.agent.agent.life.routine import load_routine

    life_dir = tmp_path / "life"
    life_dir.mkdir(parents=True, exist_ok=True)
    (life_dir / "routine.md").write_text(
        "| 开始 | 结束 | 地点 | 活动 |\n"
        "|---|---|---|---|\n"
        "| 23:00 | 02:00 | 家 | 洗漱、准备睡觉 |\n",
        encoding="utf-8",
    )
    routine = load_routine(life_dir)
    late = [slot for slot in routine.slots if slot.activity.startswith("洗漱")]
    assert late, "23:00-02:00 的跨午夜条目应被解析"
    assert late[0].end_min > 24 * 60


def test_bedtime_prep_meets_sleep(tmp_path):
    """睡前准备必须与睡觉首尾相接，中间不留空档。"""
    life = _life(tmp_path)
    slots = life.routine().slots
    prep = next(slot for slot in slots if slot.activity.startswith("洗漱"))
    sleep = next(slot for slot in slots if slot.activity == "睡觉")
    assert prep.end_min == sleep.start_min, "洗漱结束应当就是入睡时间"


def test_routine_gaps(tmp_path):
    life = _life(tmp_path)
    gaps = life.routine().gaps()
    assert gaps
    assert all(start < end for start, end in gaps)


def test_routine_file_error_falls_back(tmp_path):
    from ATRI.system.agent.agent.life.routine import load_routine

    broken = tmp_path / "routine.md"
    broken.write_text("| 开始 | 结束 |\n|---|---|\n| 乱写 | 时间 |\n", encoding="utf-8")
    fallback = load_routine(tmp_path / "life")
    assert fallback.slots
    assert fallback.source in {"builtin", "default"}


# ------------------------------------------------------------ 填入


def test_fill_and_show(tmp_path):
    life = _life(tmp_path)
    entries = [
        _entry("08:00", "09:00", place="图书馆", activity="看书"),
        _entry(
            "09:00",
            "09:20",
            kind=EntryKind.TRAVEL,
            place="",
            from_place="图书馆",
            to_place="家",
        ),
        _entry("09:20", "10:00", place="家", activity="休息"),
    ]
    result = life.fill_schedule(entries, date="2026-11-12")
    assert result.ok is True
    assert "图书馆" in result.message

    shown = life.plan("2026-11-12")
    texts = "；".join(entry.activity for entry in shown)
    assert "看书" in texts


def test_fill_shifts_routine_out_of_the_way(tmp_path):
    """撞上还没到的骨架时，骨架整体挪开，填入原样保留。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [_entry("06:00", "06:30", place="海边", activity="散步")],
        date="2026-11-12",
    )
    assert result.ok is True
    plan = life.schedules.load("2026-11-12")
    assert plan.routine, "骨架被挪过，应当写进当天存档"
    spans = {(x.start_min, x.end_min) for x in plan.entries}
    assert (360, 390) in spans, "填入原样保留在 06:00-06:30"
    wake = next(x for x in plan.routine if x.activity.startswith("起床"))
    assert wake.duration == 40, "挪动不能改变骨架长度"
    assert not wake.overlaps(360, 390), "挪完不能和填入重叠"


def test_fill_overrides_unprotected_routine(tmp_path):
    """睡前准备只是默认安排，填入可以把它挪开。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [_entry("23:00", "23:30", place="家", activity="看海")],
        date="2026-11-12",
    )
    assert result.ok is True
    texts = "；".join(entry.activity for entry in life.plan("2026-11-12"))
    assert "看海" in texts


def test_fill_splits_when_shift_is_too_far(tmp_path):
    """挪动超过 60 分钟就改成拆段，骨架原地不动。"""
    life = _life_with_routine(tmp_path, ["| 07:00 | 09:00 | 家 | 大扫除 |"])
    result = life.fill_schedule(
        [_entry("07:30", "10:00", place="家", activity="看书")],
        date="2026-11-12",
    )
    assert result.ok is True
    plan = life.schedules.load("2026-11-12")
    spans = sorted((x.start_min, x.end_min) for x in plan.entries)
    assert (9 * 60, 10 * 60) in spans, "被撞之后那段要保留"
    assert all(not (start < 9 * 60 and end > 7 * 60) for start, end in spans)
    assert life.routine().slots[0].start_min == 7 * 60, "骨架本身不该被改写"


def test_fill_skips_past_entries_and_trims_ongoing_entry(tmp_path):
    """过去的活动跳过，跨过当前时间的活动从现在开始计入。"""
    life = _life(tmp_path)
    moment = _at(9)
    result = life.fill_schedule(
        [
            _entry("08:00", "08:30", place="家", activity="已经结束"),
            _entry("08:30", "09:30", place="家", activity="正在进行"),
            _entry("09:30", "10:00", place="家", activity="稍后安排"),
        ],
        date=get_now_date(moment),
        moment=moment,
    )

    assert result.ok is True
    entries = life.schedules.load(get_now_date(moment)).entries
    assert [(x.start_min, x.end_min, x.activity) for x in entries] == [
        (9 * 60, 9 * 60 + 30, "正在进行"),
        (9 * 60 + 30, 10 * 60, "稍后安排"),
    ]
    assert any("已跳过过去的安排" in warning for warning in result.warnings)
    assert any(
        "正在进行的安排已从 09:00 开始计入" in warning for warning in result.warnings
    )


def test_fill_rejects_when_all_entries_are_past(tmp_path):
    life = _life(tmp_path)
    moment = _at(9)
    result = life.fill_schedule(
        [_entry("08:00", "08:30", place="家", activity="已经结束")],
        date=get_now_date(moment),
        moment=moment,
    )

    assert result.ok is False
    assert result.message == "没有尚未结束的安排可填入"
    assert life.schedules.load(get_now_date(moment)).entries == []


def test_fill_pushes_when_routine_is_running(tmp_path):
    """正在进行的骨架不动，填入往后推。"""
    life = _life(tmp_path)
    moment = _at(4)
    result = life.fill_schedule(
        [_entry("04:00", "04:20", place="家", activity="活动")],
        date=get_now_date(moment),
        moment=moment,
    )
    assert result.ok is True
    assert any("推迟" in warning for warning in result.warnings)
    plan = life.schedules.load(get_now_date(moment))
    spans = [(x.start_min, x.end_min) for x in plan.entries]
    assert (6 * 60, 6 * 60 + 20) in spans, "被推到睡觉结束之后"
    sleep = next(x for x in plan.routine if x.activity == "睡觉")
    assert (sleep.start_min, sleep.end_min) == (2 * 60, 6 * 60), "正在进行的骨架不动"


def test_fill_overwrites_old_entries_at_boundaries(tmp_path):
    life = _life(tmp_path)
    old = [_entry("09:00", "12:00", place="家", activity="在家")]
    assert life.fill_schedule(old, date="2026-11-12").ok is True

    new = [_entry("10:00", "11:00", place="商店街", activity="买东西")]
    result = life.fill_schedule(new, date="2026-11-12")
    assert result.ok is True

    entries = (
        life.load("2026-11-12")
        if hasattr(life, "load")
        else life.schedules.load("2026-11-12")
    )
    spans = sorted(
        (entry.start_min, entry.end_min, entry.activity) for entry in entries.entries
    )
    # 旧段在 10:00 被切开；未给 end 时新计划之后（11:00 起）的旧条目被删除
    assert any(start == 9 * 60 and end == 10 * 60 for start, end, _ in spans)
    assert any(start == 10 * 60 and end == 11 * 60 for start, end, _ in spans)
    assert not any(start == 11 * 60 and end == 12 * 60 for start, end, _ in spans)


def test_fill_adds_travel_when_place_changes(tmp_path):
    life = _life(tmp_path)
    entries = [
        _entry("09:00", "10:00", place="家", activity="在家"),
        _entry("11:00", "12:00", place="图书馆", activity="看书"),
    ]
    result = life.fill_schedule(entries, date="2026-11-12")
    assert result.ok is True
    assert any("补" in warning and "路程" in warning for warning in result.warnings)
    merged = life.plan("2026-11-12")
    assert any(entry.kind is EntryKind.TRAVEL for entry in merged)


def test_fill_requires_return_home(tmp_path):
    life = _life(tmp_path)
    result = life.fill_schedule(
        [_entry("09:00", "10:00", place="图书馆", activity="看书")],
        date="2026-11-12",
    )
    assert result.ok is True
    # 缺返程时自动补一段「回家」，并在回填里注明
    assert any("返程" in warning for warning in result.warnings)
    assert any(
        entry.kind is EntryKind.TRAVEL and entry.to_place == "家"
        for entry in life.schedules.load("2026-11-12").entries
    )


def test_fill_truncate_after(tmp_path):
    life = _life(tmp_path)
    base = [
        _entry("08:00", "09:00", place="家", activity="早饭后"),
        _entry("09:00", "10:00", place="家", activity="收拾"),
    ]
    assert life.fill_schedule(base, date="2026-11-12").ok is True

    result = life.fill_schedule(
        [_entry("08:00", "08:40", place="家", activity="临时安排")],
        date="2026-11-12",
        truncate_after=True,
    )
    assert result.ok is True
    entries = life.schedules.load("2026-11-12").entries
    assert [entry.activity for entry in entries] == ["临时安排"]


def test_parse_time_tolerates_24h_and_date_prefix():
    """模型爱写的 24:00 与带日期的串都要收，别再让整天填入因为格式全丢。"""
    assert parse_time("24:00") == datetime.time(0, 0)
    assert parse_time("2026-12-09 08:00") == datetime.time(8, 0)
    assert parse_time("2026-12-09T08:00") == datetime.time(8, 0)
    assert parse_time("08:00:00") == datetime.time(8, 0)
    for bad in ["乱写", "25:00", "24:30"]:
        try:
            parse_time(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad} 应该被拒")


def test_parse_date_accepts_relative_words():
    from ATRI.system.agent.agent.life.model import parse_date

    assert parse_date("2026-12-11") == "2026-12-11"
    assert parse_date("明天", today="2026-12-09") == "2026-12-10"
    assert parse_date("后天", today="2026-12-09") == "2026-12-11"
    assert parse_date("大后天", today="2026-12-09") == "2026-12-12"
    assert parse_date("", today="2026-12-09") == "2026-12-09"
    try:
        parse_date("下周一")
    except ValueError:
        return
    raise AssertionError("坏日期应当报错")


def test_fill_has_no_entry_limit(tmp_path):
    """不再限制一次填多少条。"""
    life = _life(tmp_path)
    entries = []
    for index in range(15):
        start = 8 * 60 + index * 15
        entries.append(
            _entry(
                f"{start // 60:02d}:{start % 60:02d}",
                f"{(start + 15) // 60:02d}:{(start + 15) % 60:02d}",
                place="家",
                activity=f"活动{index + 1}",
            )
        )
    result = life.fill_schedule(entries, date="2026-11-12")
    assert result.ok is True
    assert result.skipped == []
    assert len(life.schedules.load("2026-11-12").entries) == 15


def test_fill_accepts_end_of_day_24h(tmp_path):
    life = _life(tmp_path)
    result = life.fill_schedule(
        [_entry("21:00", "24:00", place="家", activity="看书")], date="2026-11-12"
    )
    assert result.ok is True
    (entry,) = life.schedules.load("2026-11-12").entries
    assert entry.end_min == 24 * 60


def test_fill_keeps_untouched_entries_between_fragments(tmp_path):
    """分条填入：只挖掉每条自己占的时段，中间原有的安排要留着。"""
    life = _life(tmp_path)
    assert (
        life.fill_schedule(
            [
                _entry("10:00", "11:00", place="家", activity="看书"),
                _entry("15:00", "16:00", place="家", activity="喝茶"),
            ],
            date="2026-11-12",
        ).ok
        is True
    )

    result = life.fill_schedule(
        [
            _entry("08:00", "08:40", place="家", activity="收拾"),
            _entry("20:00", "21:00", place="家", activity="看海"),
        ],
        date="2026-11-12",
    )
    assert result.ok is True
    activities = {entry.activity for entry in life.schedules.load("2026-11-12").entries}
    assert {"看书", "喝茶", "收拾", "看海"} <= activities


def test_fill_keeps_day_that_used_to_fail_whole(tmp_path):
    """日志里 2026-12-09 那次「提前吃午饭 + 12:00 出门」不该再整批作废。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [
            _entry("11:20", "12:00", place="家", activity="提前吃午饭"),
            _entry(
                "12:00",
                "12:10",
                kind=EntryKind.TRAVEL,
                place="",
                from_place="家",
                to_place="海边",
                activity="去海边",
            ),
            _entry("12:10", "14:00", place="海边", activity="散步"),
            _entry(
                "14:00",
                "14:10",
                kind=EntryKind.TRAVEL,
                place="",
                from_place="海边",
                to_place="家",
                activity="回家",
            ),
        ],
        date="2026-11-12",
    )
    assert result.ok is True
    assert result.skipped == []
    plan = life.schedules.load("2026-11-12")
    assert {entry.activity for entry in plan.entries} == {
        "提前吃午饭",
        "去海边",
        "散步",
        "回家",
    }
    for entry in plan.entries:
        assert all(
            not entry.overlaps(slot.start_min, slot.end_min) for slot in plan.routine
        )


def test_fill_covers_routine_meal_slot(tmp_path):
    """照抄固定作息的三餐不该再被挪到上午，也不该整次填入作废。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [
            _entry("08:00", "11:30", place="家", activity="看书"),
            _entry("12:00", "12:40", place="家", activity="午饭"),
            _entry("18:30", "19:10", place="家", activity="晚饭"),
        ],
        date="2026-11-12",
    )
    assert result.ok is True
    plan = life.schedules.load("2026-11-12")
    assert {entry.activity for entry in plan.entries} == {"看书", "午饭", "晚饭"}
    routine = {(slot.start_min, slot.end_min) for slot in plan.routine}
    assert (12 * 60, 12 * 60 + 40) not in routine, "被覆盖的午饭不该再单独出现"
    assert (18 * 60 + 30, 19 * 60 + 10) not in routine
    for entry in plan.entries:
        assert all(
            not entry.overlaps(slot.start_min, slot.end_min) for slot in plan.routine
        )


def test_fill_skips_only_the_bad_entry(tmp_path):
    """坏掉的那条跳过，好的照常落盘。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [
            _entry(
                "09:00",
                "10:00",
                kind=EntryKind.TRAVEL,
                place="",
                from_place="家",
                activity="出门",
            ),
            _entry("12:00", "13:00", place="图书馆", activity="看书"),
        ],
        date="2026-11-12",
    )
    assert result.ok is True
    assert any("跳过" in warning for warning in result.warnings)
    assert len(result.skipped) == 1 and "travel" in result.skipped[0]
    assert "没排进去 1 条" in result.message
    activities = [
        entry.activity
        for entry in life.schedules.load("2026-11-12").entries
        if entry.source == "fill"
    ]
    assert "出门" not in activities
    assert activities[0] == "看书"


def test_fill_is_all_or_nothing_only_when_nothing_fits(tmp_path):
    """整批都坏才算失败；失败时逐条列原因。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [
            _entry("10:00", "09:00", place="家", activity="倒着来的"),
            _entry(
                "11:00",
                "12:00",
                kind=EntryKind.TRAVEL,
                place="",
                from_place="家",
                activity="没写去哪",
            ),
        ],
        date="2026-11-12",
    )
    assert result.ok is False
    assert len(result.skipped) == 2
    assert "一条都没排进去" in result.message
    assert life.schedules.load("2026-11-12").entries == []


# ------------------------------------------------------------ 位置


def test_where_inside_routine(tmp_path):
    life = _life(tmp_path)
    state = life.location(moment=_at(2, 30))
    assert state.place == "家"
    assert state.activity


def test_where_inside_travel(tmp_path):
    life = _life(tmp_path)
    travel = _entry(
        "09:00",
        "09:20",
        kind=EntryKind.TRAVEL,
        place="",
        from_place="家",
        to_place="图书馆",
    )
    # 只有去程时自动补返程；答非所问也不该把一批合法 travel 全丢掉
    result = life.fill_schedule([travel], date="2026-11-12")
    assert result.ok is True
    # 直接用 store 造一条 travel 校验位置派生
    store = life.schedules
    plan = store.load("2026-11-12")
    plan.entries = [travel]
    store.save(plan)
    state = store.locate("2026-11-12", _at(9, 10))
    assert state.moving is True
    assert state.from_place == "家"
    assert state.to_place == "图书馆"
    assert 0 < state.eta_minutes <= 20


def test_where_in_gap_falls_back_home(tmp_path):
    life = _life(tmp_path)
    # 10:30 是 routine 的空档
    state = life.location(moment=_at(10, 30))
    assert state.place == "家"
    assert state.activity == "空闲"
    assert state.until, "空档也要有结束时间"


def test_cross_midnight_entry_written_to_both_days(tmp_path):
    """跨零点的填入两天各写一份，各持完整的一段。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [_entry("23:00", "01:00", place="家", activity="看海")],
        date="2026-11-12",
    )
    assert result.ok is True
    first = life.schedules.load("2026-11-12").entries
    assert [(x.start_min, x.end_min) for x in first] == [(23 * 60, 25 * 60)]
    nxt = life.schedules.load("2026-11-13").entries
    assert [(x.start_min, x.end_min) for x in nxt] == [(0, 60)], "次日也落盘"
    assert nxt[0].origin_start == "23:00", "次日那段要记住活动的真实开始时间"
    assert life.plan("2026-11-13")[0].origin_start == "23:00"
    state = life.location("2026-11-13", _at(0, 30))
    assert state.activity == "看海"


def test_cross_midnight_routine_row_not_duplicated(tmp_path):
    """routine 里自己写的跨零点行每天都读一遍，不该被遗留副本再显示一次。"""
    life = _life_with_routine(tmp_path, ["| 23:00 | 02:00 | 家 | 洗漱、准备睡觉 |"])
    shown = life.plan("2099-08-02")
    assert [(x.start_min, x.end_min) for x in shown] == [(23 * 60, 26 * 60)]


def test_clear_revokes_next_day_copy(tmp_path):
    """清掉第一天的跨天条目，次日那份副本要跟着消失。"""
    life = _life(tmp_path)
    life.fill_schedule(
        [_entry("23:00", "01:00", place="家", activity="看海")], date="2026-12-01"
    )
    assert life.schedules.load("2026-12-02").entries
    assert life.clear("2026-12-01") is True
    assert life.schedules.load("2026-12-02").entries == []
    assert life.location("2026-12-02", _at(0, 30)).activity == "空闲"


def test_narrowing_entry_revokes_next_day_copy(tmp_path):
    """把跨天条目改窄成不跨天，次日副本也要撤掉。"""
    life = _life(tmp_path)
    life.fill_schedule(
        [_entry("23:00", "01:00", place="家", activity="看海")], date="2026-12-01"
    )
    life.fill_schedule(
        [_entry("23:00", "23:30", place="家", activity="看海")], date="2026-12-01"
    )
    assert life.schedules.load("2026-12-02").entries == []


def test_fill_does_not_drift_routine(tmp_path):
    """被推迟的填入不该顺手把骨架挪走。"""
    life = _life(tmp_path)
    result = life.fill_schedule(
        [_entry("03:00", "03:30", place="家", activity="喝水")],
        date="2026-11-16",
    )
    assert result.ok is True
    stored = life.schedules.load("2026-11-16").routine
    sleep = next(x for x in stored if x.activity == "睡觉")
    assert (sleep.start_min, sleep.end_min) == (2 * 60, 6 * 60), "睡觉时段不该被挪"
    assert any("推迟" in warning for warning in result.warnings)


def test_filled_day_is_frozen_against_routine_change(tmp_path):
    """填过的日子存下当天骨架，之后改 routine.md 不会让已排好的安排错位。"""
    life = _life(tmp_path)
    life.fill_schedule(
        [_entry("15:00", "16:00", place="图书馆", activity="看书")], date="2099-03-05"
    )
    assert life.schedules.load("2099-03-05").routine, "填过的日子要存骨架快照"

    routine_md = tmp_path / "life" / "routine.md"
    routine_md.write_text(
        "| 开始 | 结束 | 地点 | 活动 |\n"
        "|---|---|---|---|\n"
        "| 15:00 | 16:30 | 家 | 大扫除 |\n",
        encoding="utf-8",
    )
    merged = life.schedules.merged("2099-03-05")
    overlaps = [
        (left.activity, right.activity)
        for index, left in enumerate(merged)
        for right in merged[index + 1 :]
        if left.overlaps(right.start_min, right.end_min)
    ]
    assert overlaps == [], "已排好的日子不该因为 routine.md 改动而重叠"


def test_unfilled_day_follows_routine_change(tmp_path):
    """没填过的日子不存快照，仍然跟着 routine.md 走。"""
    life = _life(tmp_path)
    assert life.schedules.load("2099-03-06").routine == []


def test_carried_entry_shows_real_start_in_prompt(tmp_path):
    """给她看的日程文本也要用活动真实起点，而不是 00:00。"""
    from ATRI.system.agent.agent.life.schedule_store import describe_day

    life = _life(tmp_path)
    life.fill_schedule(
        [_entry("23:00", "01:00", place="家", activity="看海")], date="2026-12-01"
    )
    text = describe_day(life.plan("2026-12-02"))
    assert "23:00-01:00" in text
    assert "00:00-01:00" not in text


def test_sync_keeps_unrelated_next_day_entries(tmp_path):
    """次日落在同步区间之外的安排不该被连带删掉。"""
    life = _life(tmp_path)
    plan = life.schedules.load("2026-12-02")
    plan.entries = [_entry("02:00", "02:30", place="家", activity="别的事")]
    life.schedules.save(plan)

    life.fill_schedule(
        [_entry("23:00", "01:00", place="家", activity="看海")], date="2026-12-01"
    )
    acts = [x.activity for x in life.schedules.load("2026-12-02").entries]
    assert "别的事" in acts, "区间之外的条目要保留"
    assert "看海" in acts


def test_go_creates_travel_and_stay(tmp_path):
    life = _life(tmp_path)
    result = life.go("图书馆", 10, moment=_at(9, 30))
    assert result.ok is True
    state = life.location(moment=_at(9, 35))
    assert state.moving is True
    assert state.to_place == "图书馆"
    assert "10 分钟" in result.message or "前往" in result.message


# ------------------------------------------------------------ 穿搭


def test_outfit_two_periods_and_switch(tmp_path):
    life = _life(tmp_path)
    life.set_outfit("day", "白色连衣裙")
    life.set_outfit("night", "米色居家服")

    outfit = life.outfit()
    assert outfit.day == "白色连衣裙"
    assert outfit.night == "米色居家服"

    assert "白色连衣裙" in life.outfits.prompt_text(hour=12)
    assert "米色居家服" in life.outfits.prompt_text(hour=21)
    assert outfit.current_text(21) == "米色居家服"
    assert outfit.current_text(3) == "米色居家服"


def test_outfit_before_wake_uses_previous_night(tmp_path):
    today = get_now_date()
    yesterday = (
        datetime.datetime.strptime(today, "%Y-%m-%d") - datetime.timedelta(days=1)
    ).strftime("%Y-%m-%d")
    life = _life(tmp_path)
    life.set_outfit("day", "昨天的外套", date=yesterday)
    life.set_outfit("night", "昨晚的棉睡衣", date=yesterday)
    life.set_outfit("day", "今天的外套", date=today)
    life.set_outfit("night", "今晚的睡衣", date=today)

    assert life.outfits.current_text(date=today, hour=3) == "昨晚的棉睡衣"
    assert "现在穿：昨晚的棉睡衣" in life.outfits.prompt_text(date=today, hour=3)
    assert "现在穿：昨晚的棉睡衣" in life.outfits.describe(date=today, hour=3)
    assert life.outfits.current_text(date=today, hour=6) == "今天的外套"
    assert life.outfits.current_text(date=today, hour=21) == "今晚的睡衣"


def test_outfit_before_wake_without_today_plan(tmp_path):
    today = get_now_date()
    yesterday = (
        datetime.datetime.strptime(today, "%Y-%m-%d") - datetime.timedelta(days=1)
    ).strftime("%Y-%m-%d")
    life = _life(tmp_path)
    life.set_outfit("night", "昨晚的棉睡衣", date=yesterday)

    prompt = life.outfits.prompt_text(date=today, hour=3)
    assert "今天还没决定穿什么" in prompt
    assert "现在穿：昨晚的棉睡衣" in prompt
    assert life.outfits.current_text(date=today, hour=3) == "昨晚的棉睡衣"
    assert life.outfits.current_text(date=today, hour=6) == "今天还没决定穿什么"


def test_outfit_missing_degrades(tmp_path):
    life = _life(tmp_path)
    assert life.outfits.prompt_text() == "今天还没决定穿什么"
    assert "今天还没决定穿什么" in life.outfits.describe()


def test_outfit_generate_without_model(tmp_path, monkeypatch):
    from ATRI.system.agent.agent.life import outfit as outfit_mod

    monkeypatch.setattr(outfit_mod.llm_manager, "has_slot", lambda slot: False)
    life = _life(tmp_path)
    ok, message = asyncio.run(life.generate_outfit())
    assert ok is False
    assert "保留现有穿搭" in message


# ------------------------------------------------------------ 家


def test_home_copied_from_template(tmp_path):
    life = _life(tmp_path)
    home = life.home()
    assert home.path.is_file()
    text = home.read()
    assert "## 位置" in text
    assert "## 房间" in text


def test_home_summary_compact(tmp_path):
    life = _life(tmp_path)
    summary = life.home_summary()
    assert "位置" in summary
    assert len(summary) <= 320
    assert "客厅" in summary
    assert "习惯" in summary
    assert "衣柜" not in summary, "容器不进摘要"


def test_home_edit_only_section(tmp_path):
    life = _life(tmp_path)
    home = life.home()
    result = home.edit("客厅", "新沙发、旧茶几。")
    assert "已更新" in result
    assert "新沙发" in home.read()
    assert "海边小镇" in home.read(), "其它章节必须保留"


def test_home_add_appends(tmp_path):
    life = _life(tmp_path)
    home = life.home()
    result = home.add("衣柜", "- 米色毛衣：天冷的时候")
    assert "已向" in result
    assert "米色毛衣" in home.read()


def test_home_write_rejects_missing_keys(tmp_path):
    life = _life(tmp_path)
    home = life.home()
    assert home.write("# 没有关键章节\n正文") is False
    assert "## 位置" in home.read()


def test_home_edit_backs_up(tmp_path):
    life = _life(tmp_path)
    home = life.home()
    home.edit("客厅", "换个沙发")
    backups = list((tmp_path / "life" / "home_history").glob("*.md"))
    assert backups, "写入前必须有备份"


# ------------------------------------------------------------ 提示词与函数


def test_prompt_parts_have_four_blocks(tmp_path, monkeypatch):
    life = _life(tmp_path)
    parts = life.prompt_parts()
    assert set(parts) == {"location", "schedule", "outfit", "home"}
    assert parts["location"].startswith("你")
    assert parts["outfit"]


def test_life_functions_registered():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    for name in ("plan", "wear", "home", "where", "go"):
        assert name in FunctionCallingManager.function_calling
        assert FunctionCallingManager.is_available(name) is True

    # 写类生活功能必须串行，避免同时改日程/家文件
    for name in ("plan", "wear", "home", "go"):
        assert FunctionCallingManager.function_calling[name].parallel_safe is False


def test_where_function_returns_location(tmp_path, monkeypatch):
    from ATRI.system.agent.agent import life as life_pkg
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.life.system import LifeSystem

    life = LifeSystem(tmp_path / "life")
    life.ensure()
    monkeypatch.setattr(life_pkg, "get_life_system", lambda: life)
    register_function_calling()
    result = asyncio.run(
        FunctionCallingManager.call(
            "where",
            FunctionCallingData(sender_id="", chat_id="", sender=None, data={}),
        )
    )
    assert isinstance(result, str)
    assert "你" in result


def test_plan_show_and_clear(tmp_path, monkeypatch):
    from ATRI.system.agent.agent import life as life_pkg
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )

    life = _life(tmp_path)
    monkeypatch.setattr(life_pkg, "get_life_system", lambda: life)
    # 固定「现在」为 08:00，否则 09:00 的安排会因「不能早于现在」被拒。
    monkeypatch.setattr(
        "ATRI.system.agent.agent.life.schedule_store.now_minutes", lambda m=None: 8 * 60
    )
    register_function_calling()

    show = asyncio.run(
        FunctionCallingManager.call(
            "plan",
            FunctionCallingData(
                sender_id="", chat_id="", sender=None, data={"action": "show"}
            ),
        )
    )
    assert isinstance(show, str)

    fill = life.fill_schedule(
        [
            _entry(
                "09:00",
                "09:20",
                kind=EntryKind.TRAVEL,
                place="",
                from_place="家",
                to_place="图书馆",
            ),
            _entry("09:20", "10:00", place="图书馆", activity="看书"),
            _entry(
                "10:00",
                "10:20",
                kind=EntryKind.TRAVEL,
                place="",
                from_place="图书馆",
                to_place="家",
            ),
        ],
        date=get_now_date(),
    )
    assert fill.ok is True

    clear = asyncio.run(
        FunctionCallingManager.call(
            "plan",
            FunctionCallingData(
                sender_id="", chat_id="", sender=None, data={"action": "clear"}
            ),
        )
    )
    assert "清空" in clear


def test_plan_fill_with_model(tmp_path, monkeypatch):
    """经 FC 的 fill：模型 JSON → 校验 → 落盘 → 回填；缺穿搭模型只降级。"""
    import json

    from ATRI.system.agent.agent import life as life_pkg
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.life.system import LifeSystem
    from ATRI.system.agent.llm import llm_manager

    prompt_seen = []
    current = _at(8)
    monkeypatch.setattr("ATRI.system.agent.agent.functions.life.now", lambda: current)
    monkeypatch.setattr(
        "ATRI.system.agent.agent.life.model._now_local", lambda: current
    )
    monkeypatch.setattr(
        "ATRI.system.agent.agent.life.schedule_store.now_minutes",
        lambda moment=None: 8 * 60,
    )
    life = LifeSystem(tmp_path / "life")
    life.ensure()
    monkeypatch.setattr(life_pkg, "get_life_system", lambda: life)
    monkeypatch.setattr(
        llm_manager,
        "has_slot",
        lambda slot: slot == "schedule",
    )

    async def fake_call(slot, content, event="Agent", app_id=""):
        prompt_seen.append(content)

        class _Resp:
            content = json.dumps(
                {
                    "entries": [
                        {
                            "start": "09:00",
                            "end": "09:20",
                            "kind": "travel",
                            "from": "家",
                            "to": "图书馆",
                            "activity": "前往图书馆",
                        },
                        {
                            "start": "09:20",
                            "end": "10:00",
                            "kind": "stay",
                            "place": "图书馆",
                            "activity": "看书",
                        },
                        {
                            "start": "10:00",
                            "end": "10:20",
                            "kind": "travel",
                            "from": "图书馆",
                            "to": "家",
                            "activity": "回家",
                        },
                    ]
                },
                ensure_ascii=False,
            )

        return _Resp()

    monkeypatch.setattr(llm_manager, "call_agent", fake_call)
    register_function_calling()

    result = asyncio.run(
        FunctionCallingManager.call(
            "plan",
            FunctionCallingData(
                sender_id="",
                chat_id="",
                sender=None,
                data={"action": "fill", "hint": "上午去图书馆看书"},
            ),
        )
    )
    assert "日程已更新" in result
    assert "计划日期：" in prompt_seen[0]
    assert "当前时间：08:00" in prompt_seen[0]
    assert "不要输出已经结束的安排" in prompt_seen[0]
    entries = life.plan()
    assert any(entry.kind is EntryKind.TRAVEL for entry in entries)
    assert "今天还没决定穿什么" in life.outfits.prompt_text()


def test_plan_fill_future_date(tmp_path, monkeypatch):
    """date 支持几天后的日子：写进那天，提示词也不再按当前时间卡。"""
    import json

    from ATRI.system.agent.agent import life as life_pkg
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.life.system import LifeSystem
    from ATRI.system.agent.llm import llm_manager

    seen = []
    current = _at(8)
    monkeypatch.setattr("ATRI.system.agent.agent.functions.life.now", lambda: current)
    life = LifeSystem(tmp_path / "life")
    life.ensure()
    monkeypatch.setattr(life_pkg, "get_life_system", lambda: life)
    monkeypatch.setattr(llm_manager, "has_slot", lambda slot: slot == "schedule")

    async def fake_call(slot, content, event="Agent", app_id=""):
        seen.append(content)

        class _Resp:
            content = json.dumps(
                {
                    "entries": [
                        {
                            "start": "09:00",
                            "end": "11:00",
                            "kind": "stay",
                            "place": "图书馆",
                            "activity": "看书",
                        }
                    ]
                },
                ensure_ascii=False,
            )

        return _Resp()

    monkeypatch.setattr(llm_manager, "call_agent", fake_call)
    register_function_calling()

    result = asyncio.run(
        FunctionCallingManager.call(
            "plan",
            FunctionCallingData(
                sender_id="",
                chat_id="",
                sender=None,
                data={"action": "fill", "date": "2099-12-20", "hint": "去图书馆看书"},
            ),
        )
    )
    assert "日程已更新" in result
    assert "那天还没到" in seen[0]
    assert "星期" in seen[0]
    activities = [entry.activity for entry in life.schedules.load("2099-12-20").entries]
    assert "看书" in activities

    shown = asyncio.run(
        FunctionCallingManager.call(
            "plan",
            FunctionCallingData(
                sender_id="",
                chat_id="",
                sender=None,
                data={"action": "show", "date": "2099-12-20"},
            ),
        )
    )
    assert "看书" in shown
