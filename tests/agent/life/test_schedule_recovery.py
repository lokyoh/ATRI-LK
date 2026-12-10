"""日程骨架的两种数据安全回归。

* 窗口外的条目不参与冲突求解，否则一次「部分失败」的填入会顺手删掉固定作息；
* 被填入整段盖掉的固定作息要留档，删掉填入后能还原。
"""

from __future__ import annotations

from ATRI.system.agent.agent.life.model import EntryKind, ScheduleEntry, parse_time
from ATRI.system.agent.agent.life.schedule_store import ScheduleStore

DATE = "2026-01-02"

COVERING = ("11:30", "13:30")


def _entry(start: str, end: str, activity: str, *, place: str = "家"):
    return ScheduleEntry(
        start=parse_time(start),
        end=parse_time(end),
        kind=EntryKind.STAY,
        place=place,
        activity=activity,
    )


def _store(tmp_path) -> ScheduleStore:
    store = ScheduleStore(tmp_path, tmp_path)
    plan = store.load(DATE)
    plan.routine = [
        _entry("10:00", "11:00", "读书"),
        _entry("12:00", "13:00", "午饭"),
    ]
    store.save(plan)
    return store


def _activities(entries) -> list[str]:
    return [entry.activity for entry in entries]


def test_out_of_window_entry_does_not_touch_routine(tmp_path):
    store = _store(tmp_path)

    result = store.fill(
        [_entry("09:00", "10:00", "看书"), _entry(*COVERING, "写代码")],
        date=DATE,
        start="09:00",
        end="10:00",
    )

    plan = store.load(DATE)
    assert result.ok is True, "窗口内的条目应当正常落盘"
    assert "看书" in _activities(plan.entries)
    assert "午饭" in _activities(plan.routine), "窗口外的条目不该把午饭从骨架里摘掉"
    assert not plan.routine_removed
    assert any("超出指定范围" in item for item in result.skipped)


def test_covered_routine_is_restored_after_removal(tmp_path):
    store = _store(tmp_path)

    store.fill([_entry(*COVERING, "写代码")], date=DATE)

    plan = store.load(DATE)
    assert "午饭" not in _activities(plan.routine)
    assert "午饭" in _activities(plan.routine_removed)

    assert store.remove_entry(DATE, *COVERING) is True

    plan = store.load(DATE)
    assert "午饭" in _activities(plan.routine), "删掉填入后午饭要回来"
    assert not plan.routine_removed
    assert _activities(plan.routine) == ["读书", "午饭"]


def test_routine_removed_survives_roundtrip(tmp_path):
    store = _store(tmp_path)
    store.fill([_entry(*COVERING, "写代码")], date=DATE)

    reloaded = ScheduleStore(tmp_path, tmp_path).load(DATE)

    assert "午饭" in _activities(reloaded.routine_removed)


def test_auto_return_outside_window_is_dropped(tmp_path):
    """窗口语义优先：返程落在窗口外就不写，提示说明原因。"""
    store = ScheduleStore(tmp_path, tmp_path)

    result = store.fill(
        [_entry("13:00", "14:00", "逛公园", place="公园")],
        date=DATE,
        start="13:00",
        end="14:00",
    )

    plan = store.load(DATE)
    assert result.ok is True
    assert _activities(plan.entries) == ["逛公园"]
    assert all(entry.activity != "回家" for entry in plan.entries)
    assert any("返程超出所选时间段" in item for item in result.warnings)


def test_start_only_window_ends_at_last_filled_entry(tmp_path):
    """只给 start：替换范围按裁剪后的条目推导，窗口外的旧安排必须留着。"""
    store = ScheduleStore(tmp_path, tmp_path)
    plan = store.load(DATE)
    plan.entries = [
        _entry("11:00", "12:00", "旧安排"),
        _entry("15:00", "16:00", "更晚的旧安排"),
    ]
    store.save(plan)

    result = store.fill(
        [_entry("09:00", "09:30", "太早"), _entry("10:00", "11:30", "新安排")],
        date=DATE,
        start="10:00",
    )

    plan = store.load(DATE)
    activities = _activities(plan.entries)
    assert "新安排" in activities
    assert "更晚的旧安排" in activities, "窗口之外的旧安排不该被清掉"
    assert "太早" not in activities
    assert any("超出指定范围" in item for item in result.skipped)


