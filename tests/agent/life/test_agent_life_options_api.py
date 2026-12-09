"""日程条目的类型 / 来源文案都由后端给，前端不写死。"""

import pytest


def _endpoint(path: str):
    from ATRI.system.webapi.api.tabs.agent import router

    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", None) == path
    )


def _life(tmp_path, monkeypatch):
    from ATRI.system.agent.agent.life import LifeSystem
    from ATRI.system.webapi.api.tabs.agent import schedule as api

    life = LifeSystem(tmp_path / "life")
    life.ensure()
    monkeypatch.setattr(api, "get_life_system", lambda: life)
    return life


@pytest.mark.asyncio
async def test_snapshot_carries_options_block(tmp_path, monkeypatch):
    _life(tmp_path, monkeypatch)

    result = await _endpoint("/agent/get_life")()

    assert result.suc is True
    options = result.data.options
    assert [item.value for item in options.kinds] == ["stay", "travel"]
    assert options.note_labels["carried"] == "昨日遗留"
    assert options.source_labels["routine"] == "固定作息"
    assert options.source_colors["go"] == "warning"


def test_option_tables_cover_backend_values():
    from ATRI.system.agent.agent.life import (
        ENTRY_KIND_LABELS,
        ENTRY_SOURCE_COLORS,
        ENTRY_SOURCE_LABELS,
        EntryKind,
    )

    assert set(ENTRY_KIND_LABELS) == {kind.value for kind in EntryKind}
    assert set(ENTRY_SOURCE_LABELS) == {"routine", "fill", "go"}
    assert set(ENTRY_SOURCE_COLORS) == set(ENTRY_SOURCE_LABELS)
