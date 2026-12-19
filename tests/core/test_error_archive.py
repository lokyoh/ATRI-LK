"""O3：错误记录列表与按保留期清理。"""

import asyncio
import os
import time

from ATRI import exceptions


def _write(dir_path, track_id: str, prompt: str, *, age_days: float = 0):
    dir_path.mkdir(parents=True, exist_ok=True)
    path = dir_path / f"{track_id}.json"
    path.write_text(
        f'{{"track_id": "{track_id}", "prompt": "{prompt}", '
        f'"time": "2026-01-01 00:00:00", "content": "trace"}}',
        encoding="utf-8",
    )
    if age_days:
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
    return path


def test_list_errors_orders_newest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(exceptions, "ERROR_DIR", tmp_path)
    _write(tmp_path, "old", "旧错误", age_days=3)
    _write(tmp_path, "new", "新错误", age_days=0)
    (tmp_path / "broken.json").write_text("not json", encoding="utf-8")

    items = exceptions.list_errors(10)

    assert [item.track_id for item in items] == ["new", "old"]
    assert exceptions.list_errors(1)[0].track_id == "new"
    assert exceptions.list_errors(0) == []


def test_cleanup_errors_removes_only_expired(tmp_path, monkeypatch):
    monkeypatch.setattr(exceptions, "ERROR_DIR", tmp_path)
    old = _write(tmp_path, "old", "过期", age_days=40)
    fresh = _write(tmp_path, "fresh", "保留", age_days=5)

    assert exceptions.cleanup_errors(30) == 1
    assert not old.exists()
    assert fresh.exists()
    assert exceptions.cleanup_errors(0) == 0


def test_track_error_lists_recent_when_id_empty(tmp_path, monkeypatch):
    from ATRI.system.manage.data_source import BotManager

    monkeypatch.setattr(exceptions, "ERROR_DIR", tmp_path)
    _write(tmp_path, "abc12345", "刷新失败")
    monkeypatch.setattr(
        "ATRI.system.manage.data_source.list_errors", exceptions.list_errors
    )

    text = asyncio.run(BotManager().track_error(""))

    assert "最近 20 条错误" in text
    assert "abc12345" in text
    assert "刷新失败" in text


def test_track_error_reports_missing_id(tmp_path, monkeypatch):
    import pytest

    from ATRI.system.manage.data_source import BotManager

    monkeypatch.setattr(exceptions, "ERROR_DIR", tmp_path)
    monkeypatch.setattr(
        "ATRI.system.manage.data_source.load_error", exceptions.load_error
    )

    with pytest.raises(ValueError, match="未找到追踪ID"):
        asyncio.run(BotManager().track_error("missing"))
