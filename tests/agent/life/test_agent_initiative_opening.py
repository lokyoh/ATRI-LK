"""主动开口的素材不能只有一条通路。

真实数据里 436 次主动开口判断有 64 次「放行」，全部停在
「没有值得说的素材」，整个导出里 initiative_start = 0 次。
根因是素材池只来自自我记忆（模型几乎不调 self_note，库里是空的）。
现在补上「当天日程」这条兜底，并且一次尝试只记一条 initiative。
"""

import asyncio


def _mod():
    from ATRI.system.agent.agent import initiative_start

    return initiative_start


def _entry(start, end, *, place="家", activity="活动", source="fill"):
    from ATRI.system.agent.agent.life.model import EntryKind, ScheduleEntry, parse_time

    return ScheduleEntry(
        start=parse_time(start),
        end=parse_time(end),
        kind=EntryKind.STAY,
        place=place,
        activity=activity,
        source=source,
    )


def test_tellable_skips_low_signal_activity():
    """「我正在睡觉」「刚起床洗漱」不该成为开场话题。"""
    mod = _mod()

    assert mod._tellable(_entry("02:00", "06:00", activity="睡觉")) is False
    assert mod._tellable(_entry("06:00", "06:40", activity="起床、洗漱")) is False
    assert mod._tellable(_entry("09:00", "10:00", activity="去图书馆挑书")) is True


def test_schedule_material_uses_past_entry(monkeypatch):
    """自我记忆为空时，今天已经发生的事就是可说的素材。"""
    mod = _mod()
    plan = [_entry("09:00", "10:00", activity="去图书馆挑书")]
    monkeypatch.setattr(mod, "_schedule_entries", lambda: plan)

    opening = mod._pick_from_life(set(), minute=9 * 60 + 30)

    assert opening is not None
    assert "图书馆" in opening.text


def test_schedule_material_ignores_future_entries(monkeypatch):
    """还没发生的事不能当成「我今天做了什么」。"""
    mod = _mod()
    plan = [_entry("20:00", "21:00", activity="去看电影")]
    monkeypatch.setattr(mod, "_schedule_entries", lambda: plan)

    assert mod._pick_from_life(set(), minute=9 * 60) is None


def test_schedule_material_skips_spoken_entry(monkeypatch):
    mod = _mod()
    plan = [_entry("09:00", "10:00", activity="去图书馆挑书")]
    monkeypatch.setattr(mod, "_schedule_entries", lambda: plan)
    opening = mod._pick_from_life(set(), minute=9 * 60 + 30)
    assert opening is not None

    assert mod._pick_from_life({mod._key_of(opening.text)}, minute=9 * 60 + 30) is None


def test_schedule_material_ignores_finished_entry(monkeypatch):
    """已经结束的段落不是「我正在做的事」，说出口就是错的。"""
    mod = _mod()
    plan = [_entry("09:00", "10:00", activity="去图书馆挑书")]
    monkeypatch.setattr(mod, "_schedule_entries", lambda: plan)

    assert mod._pick_from_life(set(), minute=15 * 60) is None


def test_schedule_material_prefers_filled_entry(monkeypatch):
    """自己填的条目优先，固定作息只作兜底。"""
    mod = _mod()
    plan = [
        _entry("09:00", "17:00", place="家", activity="写代码", source="routine"),
        _entry("13:00", "14:00", place="图书馆", activity="挑书", source="fill"),
    ]
    monkeypatch.setattr(mod, "_schedule_entries", lambda: plan)

    opening = mod._pick_from_life(set(), minute=13 * 60 + 30)

    assert opening is not None
    assert "图书馆" in opening.text


def test_schedule_material_prefers_latest_start(monkeypatch):
    """两条都在进行时，取最近开始的那段——那才是「此刻」。"""
    mod = _mod()
    plan = [
        _entry("08:00", "18:00", place="家", activity="写代码", source="fill"),
        _entry("13:00", "14:00", place="图书馆", activity="挑书", source="fill"),
    ]
    monkeypatch.setattr(mod, "_schedule_entries", lambda: plan)

    opening = mod._pick_from_life(set(), minute=13 * 60 + 30)

    assert opening is not None
    assert "图书馆" in opening.text


def test_self_memory_wins_over_schedule(monkeypatch):
    """两个来源都在时，优先她自己记得的事。"""
    mod = _mod()
    from ATRI.system.agent.agent import user
    from ATRI.system.agent.agent.memory.persona import tag_emotion

    monkeypatch.setattr(
        user,
        "get_self_memories",
        lambda: [tag_emotion("今天被说成机器人，有点难过", 0.9)],
    )
    monkeypatch.setattr(mod, "_load_spoken", lambda: [])
    monkeypatch.setattr(
        mod,
        "_schedule_entries",
        lambda: [_entry("09:00", "10:00", activity="去图书馆挑书")],
    )

    opening = mod.pick_opening()

    assert opening is not None
    assert "机器人" in opening.text


def test_one_attempt_records_one_event(monkeypatch):
    """先记「放行」再记「没素材」会让放行数虚高，同一秒成对出现。"""
    mod = _mod()
    from ATRI.system.agent.agent import telemetry as telemetry_mod

    events = []
    monkeypatch.setattr(
        telemetry_mod.telemetry, "initiative", lambda **kw: events.append(kw)
    )
    monkeypatch.setattr(
        mod, "should_speak_now", lambda chat_id, bot_id="", now=None: (True, "")
    )
    monkeypatch.setattr(mod, "pick_opening", lambda: None)

    asyncio.run(mod.try_speak("100000001", None))

    assert len(events) == 1
    assert events[0]["allowed"] is False
    assert "没有值得说的素材" in events[0]["reason"]
