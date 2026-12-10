"""日程写入埋点：部分成功不能记成成功。"""

from __future__ import annotations

from ATRI.system.agent.agent.life.model import EntryKind, ScheduleEntry, parse_time
from ATRI.system.agent.agent.life.system import LifeSystem

DATE = "2026-01-02"


def _entry(start: str, end: str, activity: str, *, place: str = "家"):
    return ScheduleEntry(
        start=parse_time(start),
        end=parse_time(end),
        kind=EntryKind.STAY,
        place=place,
        activity=activity,
    )


def _life(tmp_path) -> LifeSystem:
    life = LifeSystem(tmp_path / "life")
    life.ensure()
    return life


def _capture(monkeypatch) -> dict:
    from ATRI.system.agent.agent.telemetry import telemetry

    recorded: dict = {}
    monkeypatch.setattr(telemetry, "life", lambda **kwargs: recorded.update(kwargs))
    return recorded


def test_partial_fill_marks_telemetry_not_ok(tmp_path, monkeypatch):
    life = _life(tmp_path)
    recorded = _capture(monkeypatch)

    result = life.fill_schedule(
        [_entry("09:00", "10:00", "看书"), _entry("20:00", "21:00", "写代码")],
        date=DATE,
        start="09:00",
        end="10:00",
    )

    assert result.ok is True and result.skipped
    assert recorded["ok"] is False
    assert recorded["skipped"] == len(result.skipped)


def test_clean_fill_marks_telemetry_ok(tmp_path, monkeypatch):
    life = _life(tmp_path)
    recorded = _capture(monkeypatch)

    result = life.fill_schedule([_entry("09:00", "10:00", "看书")], date=DATE)

    assert result.ok is True and not result.skipped
    assert recorded["ok"] is True
    assert recorded["skipped"] == 0
