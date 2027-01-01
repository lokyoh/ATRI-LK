from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

#: 当天的时间窗口（00:00 -> 24:00），任何时刻都能填入
DAY_START_MIN = 0
DAY_END_MIN = 24 * 60

#: 跨零点条目允许的结束上限（次日 06:00）；它们的结束分钟按 +24h 累加
DAY_LAST_END_MIN = 30 * 60

#: 起床钟点；在此之前仍沿用前一天的晚间穿搭
WAKE_HOUR = 6

#: 固定作息允许的最大条数
MAX_ROUTINE_SLOTS = 32

#: 单条活动文本上限
MAX_ACTIVITY_CHARS = 60

#: 默认「家」的地点名
HOME_PLACE = "家"

CARRIED_NOTE = "carried"
"""前一天跨过零点、被搬到今天的条目。"""


class EntryKind(StrEnum):
    STAY = "stay"
    """待在某地"""

    TRAVEL = "travel"
    """从 A 到 B 的路上"""


ENTRY_KIND_LABELS: dict[str, str] = {
    EntryKind.STAY.value: "待在某地",
    EntryKind.TRAVEL.value: "在路上",
}
"""类型的中文名；WebUI 的下拉直接用这一份，不自己写死。"""

ENTRY_NOTE_LABELS: dict[str, str] = {
    CARRIED_NOTE: "昨日遗留",
    "auto": "自动补路程",
}

ENTRY_NOTE_COLORS: dict[str, str] = {CARRIED_NOTE: "warning"}

ENTRY_SOURCE_LABELS: dict[str, str] = {
    "routine": "固定作息",
    "fill": "填入",
    "go": "临时前往",
}
"""条目来源的中文名。"""

ENTRY_SOURCE_COLORS: dict[str, str] = {
    "routine": "info",
    "fill": "success",
    "go": "warning",
}


def clock_minutes(value: datetime.time) -> int:
    return int(value.hour) * 60 + int(value.minute)


def day_minutes(value: datetime.time) -> int:
    """钟点在当天窗口里的分钟数（0-1439）。"""
    return clock_minutes(value)


_CLOCK_RE = re.compile(r"^(?:\d{4}-\d{1,2}-\d{1,2}[ T])?(\d{1,2}):(\d{2})(?::\d{2})?$")


def parse_time(value: Any) -> datetime.time:
    """接受 ``time`` / ``"09:00"`` / ``"9:00"`` / ``"2026-12-09 09:00"`` / ``"24:00"``。

    ``24:00`` 归一成 ``00:00``：``end_min`` 见结束不晚于开始会往后延一天，
    正好当作当天结束。
    """
    if isinstance(value, datetime.time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, datetime.datetime):
        return value.time().replace(second=0, microsecond=0)
    text = str(value or "").strip()
    match = _CLOCK_RE.match(text)
    if not match:
        raise ValueError(f"时间格式应为 HH:MM，收到 {value!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= minute <= 59) or not (0 <= hour <= 24):
        raise ValueError(f"时间超出范围：{value!r}")
    if hour == 24:
        if minute:
            raise ValueError(f"时间超出范围：{value!r}")
        hour = 0
    return datetime.time(hour=hour, minute=minute)


def format_time(value: datetime.time | int) -> str:
    """分钟或 time → ``HH:MM``（分钟超过 24h 时取当日钟点）。"""
    if isinstance(value, int):
        minutes = value % (24 * 60)
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    return f"{value.hour:02d}:{value.minute:02d}"


def format_end(minutes: int) -> str:
    """结束时间：正好到当天末写 ``24:00``，别写成 ``00:00``。"""
    return "24:00" if minutes == DAY_END_MIN else format_time(minutes)


def entry_span(entry: ScheduleEntry) -> str:
    """``09:00-10:00``；跨天遗留用真实起点。"""
    return f"{entry.shown_start}-{format_end(entry.end_min)}"


def entry_line(entry: ScheduleEntry) -> str:
    """``09:00-10:00 在图书馆：看书`` / ``10:00-10:20 从家前往图书馆``。"""
    if entry.kind is EntryKind.TRAVEL:
        return f"{entry_span(entry)} 从{entry.from_place}前往{entry.to_place}"
    return f"{entry_span(entry)} 在{entry.place}：{entry.activity or '空闲'}"


def _now_local() -> datetime.datetime:
    """项目统一时区的当前时间。"""
    try:
        from ATRI.utils.datetime import now as atri_now

        return atri_now()
    except Exception:
        return datetime.datetime.now()


def get_now_date(now: datetime.datetime | None = None) -> str:
    """当前的日历日。"""
    current = now or _now_local()
    return current.strftime("%Y-%m-%d")


_RELATIVE_DAYS = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3}


def parse_date(value: str = "", today: str | None = None) -> str:
    """把 ``YYYY-MM-DD`` / 今天 / 明天 / 后天 / 大后天 归一成日期串。"""
    text = str(value or "").strip()
    base = today or get_now_date()
    if not text:
        return base
    if text in _RELATIVE_DAYS:
        anchor = datetime.datetime.strptime(base, "%Y-%m-%d")
        return (anchor + datetime.timedelta(days=_RELATIVE_DAYS[text])).strftime(
            "%Y-%m-%d"
        )
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"日期格式应为 YYYY-MM-DD，收到 {value!r}") from exc


def now_minutes(now: datetime.datetime | None = None) -> int:
    """当前分钟在当天窗口里的位置。"""
    current = now or _now_local()
    return int(current.hour) * 60 + int(current.minute)


@dataclass
class ScheduleEntry:
    """一条日程：待在某地，或正在路上。"""

    start: datetime.time
    end: datetime.time
    kind: EntryKind = EntryKind.STAY
    activity: str = ""
    place: str = ""
    from_place: str = ""
    to_place: str = ""
    source: str = "fill"
    note: str = ""
    #: 遗留条目 start 是当天那段的 00:00，这里记真实起点
    origin_start: str = ""
    #: 这条副本同步自哪一天，用于反向清理
    cross_from: str = ""

    @property
    def start_min(self) -> int:
        return day_minutes(self.start)

    @property
    def end_min(self) -> int:
        end = day_minutes(self.end)
        if end <= self.start_min:
            end += 24 * 60
        return end

    @property
    def duration(self) -> int:
        return max(0, self.end_min - self.start_min)

    @property
    def shown_start(self) -> str:
        """展示用开始时间：跨天遗留条目返回活动的真实起点。"""
        return self.origin_start or format_time(self.start_min)

    def contains(self, minute: int) -> bool:
        return self.start_min <= minute < self.end_min

    def overlaps(self, start: int, end: int) -> bool:
        return self.start_min < end and start < self.end_min

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "start": format_time(self.start),
            "end": format_time(self.end),
            "kind": self.kind.value,
            "activity": self.activity,
            "source": self.source,
        }
        if self.place:
            payload["place"] = self.place
        if self.from_place:
            payload["from"] = self.from_place
        if self.to_place:
            payload["to"] = self.to_place
        if self.note:
            payload["note"] = self.note
        if self.origin_start:
            payload["origin_start"] = self.origin_start
        if self.cross_from:
            payload["cross_from"] = self.cross_from
        return payload

    @classmethod
    def from_dict(cls, data: dict) -> ScheduleEntry:
        start = parse_time(data.get("start") or data.get("start_time"))
        end = parse_time(data.get("end") or data.get("end_time"))
        kind = EntryKind(str(data.get("kind") or "stay"))
        activity = str(data.get("activity") or data.get("schedule") or "").strip()
        return cls(
            start=start,
            end=end,
            kind=kind,
            activity=activity,
            place=str(data.get("place") or "").strip(),
            from_place=str(data.get("from") or data.get("from_place") or "").strip(),
            to_place=str(data.get("to") or data.get("to_place") or "").strip(),
            source=str(data.get("source") or "fill"),
            note=str(data.get("note") or ""),
            origin_start=str(data.get("origin_start") or "").strip(),
            cross_from=str(data.get("cross_from") or "").strip(),
        )


@dataclass
class DayPlan:
    """某一天的日程。

    固定作息默认不落盘；只有当天的骨架被挪动或拆段时才写进 routine，
    为空表示「照 routine.md 原样」。
    """

    date: str
    entries: list[ScheduleEntry] = field(default_factory=list)
    routine: list[ScheduleEntry] = field(default_factory=list)
    routine_removed: list[ScheduleEntry] = field(default_factory=list)
    """被填入整段盖掉、从而退出当天骨架的固定作息；删掉填入时据此还原。"""
    version: int = 1
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "date": self.date,
            "version": self.version,
            "updated_at": self.updated_at,
            "entries": [entry.to_dict() for entry in self.entries],
        }
        if self.routine:
            payload["routine"] = [entry.to_dict() for entry in self.routine]
        if self.routine_removed:
            payload["routine_removed"] = [
                entry.to_dict() for entry in self.routine_removed
            ]
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def from_dict(cls, data: dict) -> DayPlan:
        return cls(
            date=str(data.get("date") or ""),
            version=int(data.get("version") or 1),
            updated_at=float(data.get("updated_at") or 0.0),
            entries=[
                ScheduleEntry.from_dict(item)
                for item in (data.get("entries") or [])
                if isinstance(item, dict)
            ],
            routine=[
                ScheduleEntry.from_dict(item)
                for item in (data.get("routine") or [])
                if isinstance(item, dict)
            ],
            routine_removed=[
                ScheduleEntry.from_dict(item)
                for item in (data.get("routine_removed") or [])
                if isinstance(item, dict)
            ],
        )


@dataclass
class LocationState:
    """由「固定作息 + 填入层」实时派生，不依赖上次写入。"""

    place: str = HOME_PLACE
    activity: str = "空闲"
    moving: bool = False
    from_place: str = ""
    to_place: str = ""
    since: str = ""
    until: str = ""
    eta_minutes: int = 0
    source: str = ""

    def describe(self) -> str:
        if self.moving:
            eta = max(0, int(self.eta_minutes))
            return f"你正在从{self.from_place}前往{self.to_place}的路上，大约 {eta} 分钟后到。"
        place = self.place or "地点未记录"
        activity = self.activity or "空闲"
        line = f"你在{place}，{activity}"
        if self.until:
            line += f"，预计 {self.until} 离开"
        return line + "。"


@dataclass
class OutfitPlan:
    date: str
    day: str = ""
    night: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "day": self.day,
            "night": self.night,
            "updated_at": self.updated_at,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def from_dict(cls, data: dict) -> OutfitPlan:
        return cls(
            date=str(data.get("date") or ""),
            day=str(data.get("day") or "").strip(),
            night=str(data.get("night") or "").strip(),
            updated_at=float(data.get("updated_at") or 0.0),
        )

    def current_text(self, hour: int, night_hour: int = 20) -> str:
        """20:00 以后与凌晨睡眠时段穿晚上那套。"""
        night = hour >= night_hour or hour < WAKE_HOUR
        text = self.night if night else self.day
        return text or "今天还没决定穿什么"
