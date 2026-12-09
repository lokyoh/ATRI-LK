"""P6 收尾：数据迁移与文档一致性。"""

import json

import pytest


def test_migration_writes_report(tmp_path, monkeypatch):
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
                },
                "2026-11-13": {
                    "outfit": "深蓝色外套",
                    "schedule": [
                        {
                            "start_time": "10:00",
                            "end_time": "11:00",
                            "schedule": "散步",
                        },
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    days = mig.migrate(legacy)
    assert days == 2

    report = json.loads(
        (tmp_path / "life" / "migration-report.json").read_text(encoding="utf-8")
    )
    assert report["days"] == 2
    assert report["legacy_entries"] == 3
    assert report["source"].endswith("ATRI_schedule.json")
    assert report["generated_at"] > 0

    # 迁移前备份旧文件
    backups = list(tmp_path.glob("ATRI_schedule.json.bak.*"))
    assert backups, "旧日程必须备份"


def test_migration_is_idempotent(tmp_path, monkeypatch):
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
                        {"start_time": "09:00", "end_time": "10:00", "schedule": "看书"}
                    ],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert mig.migrate(legacy) == 1
    assert mig.migrate(legacy) == 0


def test_telemetry_has_new_events():
    from ATRI.system.agent.agent.telemetry import Telemetry

    telemetry = Telemetry()
    telemetry.enabled = False  # 不落盘，只验证方法存在
    assert hasattr(telemetry, "chat_render")
    assert hasattr(telemetry, "outbox")
    assert hasattr(telemetry, "life")


def test_release_body_under_limit():
    """release.md 正文 ≤300 字（技能 atrilk-release 的硬限制）。"""
    from pathlib import Path

    path = Path("release.md")
    if not path.is_file():
        pytest.skip("release.md 不存在")
    text = path.read_text(encoding="utf-8")
    body = "".join(line for line in text.splitlines() if not line.startswith("#"))
    assert len(body) <= 300, f"release.md 正文 {len(body)} 字，超过 300"
