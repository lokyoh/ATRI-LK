"""生活系统 API 与旧日程迁移。"""

import json

import pytest


def _endpoint(path: str):
    from ATRI.system.webapi.api.tabs.agent import router

    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", None) == path
    )


def _life(tmp_path, monkeypatch):
    from ATRI.system.agent.agent.life.system import LifeSystem
    from ATRI.system.webapi.api.tabs.agent import schedule as api

    life = LifeSystem(tmp_path / "life")
    life.ensure()
    # API 模块在 import 时绑定了符号，必须同时替换；否则会落到真实 data 目录。
    monkeypatch.setattr(api, "get_life_system", lambda: life)
    return life


def test_life_routes_registered():
    from ATRI.system.webapi.api.tabs.agent import router

    paths = {getattr(route, "path", "") for route in router.routes}
    for path in (
        "/agent/get_life",
        "/agent/set_outfit",
        "/agent/set_home",
        "/agent/fill_life_plan",
        "/agent/remove_life_plan_entry",
        "/agent/clear_life_plan",
    ):
        assert path in paths, path
    assert "agent" in router.prefix


@pytest.mark.asyncio
async def test_get_life_snapshot(tmp_path, monkeypatch):
    _life(tmp_path, monkeypatch)
    result = await _endpoint("/agent/get_life")()
    assert result.suc is True
    assert result.data.location.text.startswith("你")
    assert isinstance(result.data.schedule, list)
    assert result.data.home.summary
    assert result.data.outfit.current


@pytest.mark.asyncio
async def test_get_life_outfit_before_wake_uses_previous_night(tmp_path, monkeypatch):
    import datetime

    from ATRI.system.agent.agent.life.model import get_now_date
    from ATRI.system.webapi.api.tabs.agent import schedule as api

    life = _life(tmp_path, monkeypatch)
    today = get_now_date()
    yesterday = (
        datetime.datetime.strptime(today, "%Y-%m-%d") - datetime.timedelta(days=1)
    ).strftime("%Y-%m-%d")
    life.set_outfit("night", "昨晚的棉睡衣", date=yesterday)
    monkeypatch.setattr(api, "_now_hour", lambda: 3)

    result = await _endpoint("/agent/get_life")(date=today)
    assert result.suc is True
    assert result.data.outfit.current == "昨晚的棉睡衣"


@pytest.mark.asyncio
async def test_set_outfit_endpoint(tmp_path, monkeypatch):
    from ATRI.system.webapi.api.tabs.agent.schedule import SetOutfitModel

    _life(tmp_path, monkeypatch)
    ok = await _endpoint("/agent/set_outfit")(
        SetOutfitModel(period="night", text="米色睡衣")
    )
    assert ok.suc is True
    assert ok.data.night == "米色睡衣"

    bad = await _endpoint("/agent/set_outfit")(
        SetOutfitModel(period="noon", text="什么")
    )
    assert bad.suc is False
    assert bad.code == 400


@pytest.mark.asyncio
async def test_set_home_endpoint(tmp_path, monkeypatch):
    from ATRI.system.webapi.api.tabs.agent.schedule import HomeEditModel

    _life(tmp_path, monkeypatch)
    edited = await _endpoint("/agent/set_home")(
        HomeEditModel(action="edit", section="客厅", content="新沙发。")
    )
    assert edited.suc is True
    assert "新沙发" in edited.data.content

    shown = await _endpoint("/agent/set_home")(
        HomeEditModel(action="show", section="客厅")
    )
    assert shown.suc is True
    assert "新沙发" in shown.data.content

    missing = await _endpoint("/agent/set_home")(
        HomeEditModel(action="edit", section="不存在的房间", content="x")
    )
    assert missing.suc is False
    assert missing.code == 400
    assert "没有" in missing.info


@pytest.mark.asyncio
async def test_fill_life_plan_endpoint(tmp_path, monkeypatch):
    """WebUI 写日程：跨零点的条目两天各写一份。"""
    from ATRI.system.webapi.api.tabs.agent.schedule import FillPlanModel

    life = _life(tmp_path, monkeypatch)
    payload = FillPlanModel(
        date="2099-10-01",
        entries=[
            {
                "start": "23:00",
                "end": "01:00",
                "kind": "stay",
                "place": "家",
                "activity": "看海",
            },
        ],
    )
    ok = await _endpoint("/agent/fill_life_plan")(payload)
    assert ok.suc is True
    spans = [(x.start, x.end) for x in ok.data.schedule if x.source == "fill"]
    assert spans == [("23:00", "01:00")]
    nxt = life.schedules.load("2099-10-02").entries
    assert [(x.start_min, x.end_min) for x in nxt] == [(0, 60)]

    bad = await _endpoint("/agent/fill_life_plan")(
        FillPlanModel(date="2099-10-01", entries=[{"start": "乱写", "end": "01:00"}])
    )
    assert bad.suc is False
    assert bad.code == 400


@pytest.mark.asyncio
async def test_remove_life_plan_entry_endpoint(tmp_path, monkeypatch):
    """删单条：跨天条目在次日的副本也要一起撤掉。"""
    from ATRI.system.webapi.api.tabs.agent.schedule import (
        FillPlanModel,
        RemovePlanEntryModel,
    )

    life = _life(tmp_path, monkeypatch)
    filled = await _endpoint("/agent/fill_life_plan")(
        FillPlanModel(
            date="2099-10-01",
            entries=[
                {
                    "start": "23:00",
                    "end": "01:00",
                    "kind": "stay",
                    "place": "家",
                    "activity": "看海",
                },
            ],
        )
    )
    assert filled.suc is True
    assert life.schedules.load("2099-10-02").entries

    removed = await _endpoint("/agent/remove_life_plan_entry")(
        RemovePlanEntryModel(
            date="2099-10-01", start="23:00", end="01:00", activity="看海"
        )
    )
    assert removed.suc is True
    assert [x.activity for x in removed.data.schedule if x.source == "fill"] == []
    assert life.schedules.load("2099-10-02").entries == []

    missing = await _endpoint("/agent/remove_life_plan_entry")(
        RemovePlanEntryModel(
            date="2099-10-01", start="23:00", end="01:00", activity="看海"
        )
    )
    assert missing.suc is False
    assert missing.code == 400


@pytest.mark.asyncio
async def test_clear_life_plan_endpoint(tmp_path, monkeypatch):
    from ATRI.system.agent.agent.life import (
        EntryKind,
        ScheduleEntry,
        get_now_date,
        parse_time,
    )

    life = _life(tmp_path, monkeypatch)
    date = get_now_date()
    life.fill_schedule(
        [
            ScheduleEntry(
                start=parse_time("09:00"),
                end=parse_time("09:20"),
                kind=EntryKind.TRAVEL,
                from_place="家",
                to_place="图书馆",
                activity="前往",
            ),
            ScheduleEntry(
                start=parse_time("09:20"),
                end=parse_time("10:00"),
                place="图书馆",
                activity="看书",
            ),
            ScheduleEntry(
                start=parse_time("10:00"),
                end=parse_time("10:20"),
                kind=EntryKind.TRAVEL,
                from_place="图书馆",
                to_place="家",
                activity="回家",
            ),
        ],
        date=date,
    )
    result = await _endpoint("/agent/clear_life_plan")(date=date)
    assert result.suc is True
    assert all(entry.source != "fill" for entry in result.data.schedule)


def test_migration_converts_legacy(tmp_path, monkeypatch):
    from ATRI.system.agent.agent.life.system import LifeSystem
    from scripts import migrate_agent_life as mig

    monkeypatch.setattr(mig, "LifeSystem", lambda: LifeSystem(tmp_path / "life"))
    legacy = tmp_path / "ATRI_schedule.json"
    legacy.write_text(
        json.dumps(
            {
                "2026-11-12": {
                    "outfit": "白色连衣裙",
                    "schedule": [
                        {
                            "start_time": "09:00",
                            "end_time": "11:00",
                            "schedule": "看书",
                        },
                        {
                            "start_time": "11:00",
                            "end_time": "12:00",
                            "schedule": "午饭",
                        },
                    ],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    count = mig.migrate(legacy)
    assert count == 1

    life = LifeSystem(tmp_path / "life")
    entries = life.schedules.load("2026-11-12").entries
    assert len(entries) == 2
    assert all(entry.source == "legacy" for entry in entries)
    outfit = life.outfits.load("2026-11-12")
    assert outfit.day == "白色连衣裙"

    # 幂等：已有填入条目时跳过
    assert mig.migrate(legacy) == 0
