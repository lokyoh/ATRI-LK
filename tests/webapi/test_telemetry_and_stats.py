"""J12/J13：埋点汇总与统计周期口径。"""

import asyncio
import json
from datetime import datetime
from typing import ClassVar

import pytest


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def test_get_telemetry_aggregates_turn_and_initiative(monkeypatch, tmp_path):
    from ATRI.system.webapi.api.tabs.agent import telemetry_api

    monkeypatch.setattr(telemetry_api, "_telemetry_dir", lambda: tmp_path)
    rows = [
        {
            "event": "turn",
            "rounds": 2,
            "duration": 3.0,
            "hit_limit": False,
            "failed": False,
            "proactive": True,
            "mode": "proactive",
        },
        {
            "event": "turn",
            "rounds": 5,
            "duration": 5.0,
            "hit_limit": True,
            "failed": True,
            "proactive": False,
            "mode": "chat",
        },
        {
            "event": "turn",
            "rounds": 2,
            "duration": 1.0,
            "hit_limit": False,
            "failed": False,
            "proactive": False,
            "mode": "chat",
        },
        {"event": "initiative", "kind": "reply", "allowed": True, "reason": ""},
        {"event": "initiative", "kind": "reply", "allowed": False, "reason": "限流"},
        {"event": "initiative", "kind": "start", "allowed": False, "reason": "冷群"},
        {"event": "initiative", "kind": "start", "allowed": True, "reason": "时段"},
        {"event": "initiative", "kind": "start", "allowed": False},
    ]
    (tmp_path / "2026-12-24.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    endpoint = _endpoint(telemetry_api.router, "/get_telemetry")
    res = asyncio.run(endpoint())

    assert res.suc is True
    turn = res.data.turn
    assert turn["turns"] == 3
    assert turn["failed"] == 1
    assert turn["hit_limit"] == 1
    assert turn["hit_limit_rate"] == pytest.approx(0.3333)
    assert turn["proactive"] == 1
    assert turn["avg_rounds"] == 3.0
    assert {item.key: item.count for item in turn["rounds"]} == {"2": 2, "5": 1}
    assert [item.key for item in turn["rounds"]] == ["2", "5"]
    assert {item.key: item.count for item in turn["mode"]} == {
        "chat": 2,
        "proactive": 1,
    }

    initiative = res.data.initiative
    assert initiative["reply"]["total"] == 2
    assert initiative["reply"]["allowed"] == 1
    assert initiative["reply"]["denied"] == 1
    assert initiative["reply"]["denied_reasons"][0].key == "限流"
    assert initiative["start"]["total"] == 3
    assert initiative["start"]["allowed"] == 1
    assert initiative["start"]["denied"] == 2
    denied = {item.key: item.count for item in initiative["start"]["denied_reasons"]}
    assert denied == {"冷群": 1, "(未给原因)": 1}
    assert {item.key: item.count for item in res.data.initiative_start} == {
        "冷群": 1,
        "(未给原因)": 1,
    }


class _FakeStats:
    calls: ClassVar[list[tuple[str, dict]]] = []

    @classmethod
    def filter(cls, **kwargs):
        cls.calls.append((cls.__name__, kwargs))
        return cls

    @classmethod
    def annotate(cls):
        return cls

    @classmethod
    async def count(cls):
        return 7


class _FixedDateTime:
    @classmethod
    def now(cls):
        return datetime(2026, 12, 24, 10, 30, 45)


def test_main_count_windows_include_seconds(monkeypatch):
    from ATRI.system.webapi.api.tabs.main import data_source as ds

    class FakeMessage(_FakeStats):
        calls: ClassVar[list] = []

    class FakeService(_FakeStats):
        calls: ClassVar[list] = []

    monkeypatch.setattr(ds, "MessageStatistics", FakeMessage)
    monkeypatch.setattr(ds, "ServiceStatistics", FakeService)
    monkeypatch.setattr(ds, "now", lambda: datetime(2026, 12, 24, 10, 30, 45))

    chat = asyncio.run(ds.ApiDataSource.get_all_chat_count(None))
    assert chat.num == 7
    starts = [
        args["created_at__gte"]
        for _, args in FakeMessage.calls
        if "created_at__gte" in args
    ]
    assert starts == [
        datetime(2026, 12, 24, 0, 0, 0),
        datetime(2026, 12, 17, 0, 0, 0),
        datetime(2026, 11, 24, 0, 0, 0),
        datetime(2025, 12, 24, 0, 0, 0),
    ]

    asyncio.run(ds.ApiDataSource.get_all_call_count(None))
    call_starts = [
        args["created_at__gte"]
        for _, args in FakeService.calls
        if "created_at__gte" in args
    ]
    assert call_starts == starts


def test_dashboard_windows_include_seconds(monkeypatch):
    from ATRI.system.webapi.api.tabs.dashboard import data_source as ds

    class FakeMessage(_FakeStats):
        calls: ClassVar[list] = []

    class FakeService(_FakeStats):
        calls: ClassVar[list] = []

    monkeypatch.setattr(ds, "MessageStatistics", FakeMessage)
    monkeypatch.setattr(ds, "ServiceStatistics", FakeService)
    monkeypatch.setattr(ds, "datetime", _FixedDateTime)

    asyncio.run(ds.ApiDataSource.get_chat_and_call_count(None))
    day_starts = [
        args["created_at__gte"]
        for _, args in FakeMessage.calls
        if "created_at__gte" in args
    ]
    assert day_starts == [datetime(2026, 12, 24, 0, 0, 0)]

    FakeMessage.calls = []
    FakeService.calls = []
    asyncio.run(ds.ApiDataSource.get_all_chat_and_call_count(None))
    all_starts = [
        args["created_at__gte"]
        for _, args in FakeMessage.calls
        if "created_at__gte" in args
    ]
    assert all_starts == [
        datetime(2026, 12, 17, 0, 0, 0),
        datetime(2026, 11, 24, 0, 0, 0),
        datetime(2025, 12, 24, 0, 0, 0),
    ]


def test_dashboard_stats_endpoint_combines_all_sources(monkeypatch):
    from ATRI.system.webapi.api.tabs import dashboard

    calls: list[tuple[str, str | None]] = []

    async def fake_count(bot_id):
        calls.append(("count", bot_id))
        return {"kind": "count"}

    async def fake_all(bot_id):
        calls.append(("all", bot_id))
        return {"kind": "all"}

    async def fake_month(bot_id):
        calls.append(("month", bot_id))
        return {"kind": "month"}

    monkeypatch.setattr(dashboard.ApiDataSource, "get_chat_and_call_count", fake_count)
    monkeypatch.setattr(
        dashboard.ApiDataSource, "get_all_chat_and_call_count", fake_all
    )
    monkeypatch.setattr(dashboard.ApiDataSource, "get_chat_and_call_month", fake_month)

    endpoint = _endpoint(dashboard.router, "/dashboard/get_dashboard_stats")
    res = asyncio.run(endpoint(bot_id="42"))

    assert res.suc is True
    assert res.data["count"] == {"kind": "count"}
    assert res.data["all"] == {"kind": "all"}
    assert res.data["month"] == {"kind": "month"}
    assert calls == [("count", "42"), ("all", "42"), ("month", "42")]
