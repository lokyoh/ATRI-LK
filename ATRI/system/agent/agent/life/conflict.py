from __future__ import annotations

from .model import (
    DAY_END_MIN,
    DAY_START_MIN,
    EntryKind,
    ScheduleEntry,
    entry_span,
    format_time,
    parse_time,
)

#: 单条骨架最多挪动的分钟数；超过就改用拆段
SHIFT_LIMIT_MIN = 60

#: 拆段后每一段的最小长度，太短的碎片直接丢弃
MIN_SEGMENT_MIN = 5


#: 一次处理最多走多少步，防止病态输入死循环
MAX_STEPS = 200


def _clone(entry: ScheduleEntry, *, start: int, end: int) -> ScheduleEntry:
    return ScheduleEntry(
        start=parse_time(format_time(start)),
        end=parse_time(format_time(end)),
        kind=entry.kind,
        activity=entry.activity,
        place=entry.place,
        from_place=entry.from_place,
        to_place=entry.to_place,
        source=entry.source,
        note=entry.note,
        origin_start=entry.origin_start,
        cross_from=entry.cross_from,
    )


def _hit(slots: list[ScheduleEntry], start: int, end: int, skip: int = -1) -> int:
    for index, slot in enumerate(slots):
        if index != skip and slot.overlaps(start, end):
            return index
    return -1


def _fits(
    slots: list[ScheduleEntry],
    start: int,
    duration: int,
    skip: int,
    placed: list[ScheduleEntry],
) -> bool:
    if start < DAY_START_MIN or start + duration > DAY_END_MIN:
        return False
    if _hit(slots, start, start + duration, skip) != -1:
        return False
    # 已经摆好的填入条目也算占用：骨架挪过去不能压到它们。
    return _hit(placed, start, start + duration) == -1


def _shift(
    slots: list[ScheduleEntry],
    index: int,
    blocker: ScheduleEntry,
    frozen: set[int],
    placed: list[ScheduleEntry],
) -> list[ScheduleEntry] | None:
    """把 slots[index] 挪开以避开 blocker；挪不动或会撞上别人就返回 None。

    只挪这一条，不连锁推挤别的骨架——否则一次推迟能把整张作息表拖偏。
    """
    if id(slots[index]) in frozen:
        return None
    slot = slots[index]
    duration = slot.duration
    if duration <= 0:
        return None
    for start in (blocker.start_min - duration, blocker.end_min):
        if start == slot.start_min or abs(start - slot.start_min) > SHIFT_LIMIT_MIN:
            continue
        if not _fits(slots, start, duration, index, placed):
            continue
        moved = list(slots)
        moved[index] = _clone(slot, start=start, end=start + duration)
        return moved
    return None


def _split(entry: ScheduleEntry, slot: ScheduleEntry) -> list[ScheduleEntry]:
    """绕开骨架拆成两段；每段只保留自己那段真正开始的时间作为起点。"""
    parts: list[ScheduleEntry] = []
    origin = entry.origin_start or format_time(entry.start_min)
    if slot.start_min - entry.start_min >= MIN_SEGMENT_MIN:
        head = _clone(entry, start=entry.start_min, end=slot.start_min)
        head.origin_start = origin
        parts.append(head)
    if entry.end_min - slot.end_min >= MIN_SEGMENT_MIN:
        tail = _clone(entry, start=slot.end_min, end=entry.end_min)
        tail.origin_start = ""
        parts.append(tail)
    return parts


def _sweep(
    slots: list[ScheduleEntry],
    placed: list[ScheduleEntry],
    skipped: list[str],
) -> list[ScheduleEntry]:
    """兜底：任何与骨架或彼此重叠的条目一律丢掉，保证落盘的东西不互相压。"""
    kept: list[ScheduleEntry] = []
    for entry in sorted(placed, key=lambda item: (item.start_min, -item.duration)):
        if _hit(slots, entry.start_min, entry.end_min) != -1:
            skipped.append(f"{entry_span(entry)} 与固定作息重叠，已跳过")
            continue
        if _hit(kept, entry.start_min, entry.end_min) != -1:
            skipped.append(f"{entry_span(entry)} 与已排好的安排重叠，已跳过")
            continue
        kept.append(entry)
    return kept


def resolve(
    entries: list[ScheduleEntry],
    slots: list[ScheduleEntry],
    now_min: int | None,
    frozen_extra: set[int] | None = None,
) -> tuple[
    list[ScheduleEntry],
    list[ScheduleEntry],
    list[str],
    list[str],
    list[ScheduleEntry],
]:
    """返回 (骨架, 成功放入的条目, 提示, 被跳过的条目原因, 被覆盖掉的骨架段)。

    按条目处理：哪条放不进去就只跳过哪条，其余照常放进今天。
    ``frozen_extra`` 是额外不许挪动的骨架下标（例如昨天跨零点的尾巴）。
    """
    skeleton = [_clone(slot, start=slot.start_min, end=slot.end_min) for slot in slots]
    placed: list[ScheduleEntry] = []
    notes: list[str] = []
    skipped: list[str] = []
    removed: list[ScheduleEntry] = []
    # 正在进行的骨架不许挪，只能让填入绕开它。
    frozen = {
        id(slot)
        for slot in skeleton
        if now_min is not None and slot.start_min <= now_min < slot.end_min
    }
    frozen |= {
        id(skeleton[index])
        for index in (frozen_extra or ())
        if 0 <= index < len(skeleton)
    }

    for entry in sorted(entries, key=lambda item: item.start_min):
        if now_min is not None and entry.start_min < now_min:
            skipped.append(f"{entry_span(entry)} 已经过去，已跳过")
            continue
        pending = [entry]
        steps = 0
        while pending:
            steps += 1
            if steps > MAX_STEPS:
                skipped.append(f"{entry_span(pending[0])} 冲突太多，已跳过")
                break
            part = pending.pop(0)
            hit = _hit(skeleton, part.start_min, part.end_min)
            if hit == -1:
                if _hit(placed, part.start_min, part.end_min) == -1:
                    placed.append(part)
                else:
                    skipped.append(f"{entry_span(part)} 与已排好的安排重叠，已跳过")
                continue
            slot = skeleton[hit]
            # 填入把骨架整段盖住时让骨架退场，而不是把午饭挪到上午。
            if slot.start_min >= part.start_min and slot.end_min <= part.end_min:
                skeleton.pop(hit)
                removed.append(slot)
                notes.append(
                    f"「{slot.activity}」已被 {entry_span(part)} 覆盖，当天不再单独安排"
                )
                pending.insert(0, part)
                continue
            if id(slot) not in frozen:
                shifted = _shift(skeleton, hit, part, frozen, placed)
                if shifted is not None:
                    skeleton = shifted
                    pending.insert(0, part)
                    continue
                if part.kind is EntryKind.STAY:
                    parts = _split(part, slot)
                    if parts:
                        notes.append(
                            f"{entry_span(part)} 被「{slot.activity}」拆成 {len(parts)} 段"
                        )
                        pending = parts + pending
                        continue
            delayed = _clone(part, start=slot.end_min, end=slot.end_min + part.duration)
            if delayed.end_min > DAY_END_MIN or (
                _hit(placed, delayed.start_min, delayed.end_min) != -1
            ):
                skipped.append(
                    f"{entry_span(part)} 撞上「{slot.activity}」，当天没有空位，已跳过"
                )
                break
            notes.append(
                f"{entry_span(part)} 撞上「{slot.activity}」，已推迟到 {format_time(delayed.start)}"
            )
            pending.insert(0, delayed)

    placed = _sweep(skeleton, placed, skipped)
    placed.sort(key=lambda item: item.start_min)
    skeleton.sort(key=lambda item: item.start_min)
    return skeleton, placed, notes, skipped, removed
