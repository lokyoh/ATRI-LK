"""J5 / J6 / J7：错误中心、自检面板与磁盘占用接口。"""

import asyncio
import os
import time
from types import SimpleNamespace

from ATRI.selfcheck import CheckResult


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


def _write_error(dir_path, track_id: str, prompt: str, *, age_days: float = 0):
    dir_path.mkdir(parents=True, exist_ok=True)
    path = dir_path / f"{track_id}.json"
    path.write_text(
        f'{{"track_id": "{track_id}", "prompt": "{prompt}", '
        f'"time": "2026-12-17 00:00:00", "content": "trace"}}',
        encoding="utf-8",
    )
    if age_days:
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
    return path


def test_system_errors_list_detail_and_cleanup(tmp_path, monkeypatch):
    from ATRI import exceptions
    from ATRI.system.webapi.api.tabs import system as system_api

    monkeypatch.setattr(exceptions, "ERROR_DIR", tmp_path)
    _write_error(tmp_path, "old", "旧错误", age_days=40)
    _write_error(tmp_path, "new", "新错误")

    list_endpoint = _endpoint(system_api.router, "/system/errors")
    res = asyncio.run(list_endpoint(limit=10))
    assert res.suc is True
    assert [item.track_id for item in res.data] == ["new", "old"]

    detail_endpoint = _endpoint(system_api.router, "/system/error_detail")
    detail = asyncio.run(detail_endpoint(track_id="new"))
    assert detail.suc is True
    assert detail.data.prompt == "新错误"

    missing = asyncio.run(detail_endpoint(track_id="absent"))
    assert missing.suc is False
    assert missing.code == 404

    invalid = asyncio.run(detail_endpoint(track_id="../secret"))
    assert invalid.suc is False
    assert invalid.code == 400

    cleanup_endpoint = _endpoint(system_api.router, "/system/cleanup_errors")
    cleaned = asyncio.run(
        cleanup_endpoint(param=system_api.CleanupErrorsParam(keep_days=30))
    )
    assert cleaned.suc is True
    assert cleaned.data["removed"] == 1
    assert not (tmp_path / "old.json").exists()
    assert (tmp_path / "new.json").exists()

    bad = asyncio.run(
        cleanup_endpoint(param=system_api.CleanupErrorsParam(keep_days=0))
    )
    assert bad.suc is False
    assert bad.code == 400


def test_system_selfcheck_endpoint(monkeypatch):
    from ATRI.system.webapi.api.tabs import system as system_api

    async def fake_checks():
        return [
            CheckResult("Python", True, "3.12.0"),
            CheckResult("端口", False, "已被占用", "换端口"),
            CheckResult("模型槽位", True, "未初始化", skipped=True),
        ]

    monkeypatch.setattr(system_api, "run_checks", fake_checks)

    endpoint = _endpoint(system_api.router, "/system/selfcheck")
    res = asyncio.run(endpoint())
    assert res.suc is True
    assert [item["name"] for item in res.data] == ["Python", "端口", "模型槽位"]
    assert res.data[1]["ok"] is False
    assert res.data[1]["hint"] == "换端口"
    assert res.data[2]["skipped"] is True


def test_auth_traces_endpoint_aggregates_p95_and_sorts(monkeypatch):
    from ATRI.auth.reason import BlockReason
    from ATRI.auth.trace import TraceBuffer
    from ATRI.system.webapi.api.tabs import system as system_api

    buf = TraceBuffer(capacity=50)
    for idx, duration in enumerate([10, 20, 30, 40, 50], start=1):
        buf.record(
            decision="allow",
            stage="service",
            reason=None,
            service="农场",
            bot_id="1",
            user_id="u1",
            group_id="g1",
            duration_ms=duration,
            trace_id=f"farm-{idx}",
        )
    for idx, duration in enumerate([100, 200, 300], start=1):
        buf.record(
            decision="deny",
            stage="service",
            reason=BlockReason.SERVICE_CD,
            service="钓鱼",
            bot_id="1",
            user_id="u2",
            group_id="g2",
            duration_ms=duration,
            trace_id=f"fish-{idx}",
        )
    monkeypatch.setattr(system_api, "trace_buffer", buf)

    endpoint = _endpoint(system_api.router, "/system/auth_traces")
    res = asyncio.run(endpoint(service=None, limit=3))
    assert res.suc is True
    assert res.data["total"] == 8
    assert res.data["capacity"] == 50
    services = res.data["services"]
    assert [item["service"] for item in services] == ["钓鱼", "农场"]
    assert services[0]["count"] == 3
    assert services[0]["deny"] == 3
    assert services[0]["p95_ms"] == 300.0
    assert services[0]["max_ms"] == 300.0
    assert services[1]["p95_ms"] == 50.0
    assert services[1]["avg_ms"] == 30.0
    assert [item["trace_id"] for item in res.data["traces"]] == [
        "fish-3",
        "fish-2",
        "fish-1",
    ]

    filtered = asyncio.run(endpoint(service="农场", limit=10))
    assert filtered.suc is True
    assert filtered.data["total"] == 5
    assert [item["service"] for item in filtered.data["services"]] == ["农场"]
    assert len(filtered.data["traces"]) == 5


def test_system_folder_sizes_endpoint(monkeypatch, tmp_path):
    from ATRI.system.webapi.api.tabs import system as system_api

    async def fake_disk(path):
        return [
            SimpleNamespace(
                name="data", size=12.5, full_path=str(tmp_path / "data"), is_dir=True
            )
        ]

    monkeypatch.setattr(system_api, "validate_path", lambda path: (tmp_path, None))
    monkeypatch.setattr(system_api, "get_system_disk", fake_disk)

    endpoint = _endpoint(system_api.router, "/system/folder_sizes")
    res = asyncio.run(endpoint())
    assert res.suc is True
    assert res.data[0].name == "data"
    assert res.data[0].size == 12.5

    monkeypatch.setattr(
        system_api, "validate_path", lambda path: (None, "访问路径超出允许范围")
    )
    rejected = asyncio.run(endpoint(path="../outside"))
    assert rejected.suc is False
    assert rejected.code == 400

    monkeypatch.setattr(
        system_api, "validate_path", lambda path: (tmp_path / "not-exist", None)
    )
    missing = asyncio.run(endpoint(path="not-exist"))
    assert missing.suc is False
    assert missing.code == 404
