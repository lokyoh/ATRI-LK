"""O1：统一自检入口。"""

import socket
import types

from ATRI.selfcheck import (
    CheckResult,
    check_database,
    check_disk,
    check_python,
    format_results,
)


def test_python_version_gate():
    assert check_python((3, 12, 1)).ok
    assert not check_python((3, 10, 9)).ok
    assert "3.12" in check_python((3, 10, 9)).detail


def test_database_writable_and_unwritable(tmp_path, monkeypatch):
    db = tmp_path / "sql" / "ATRI.sqlite3"
    assert check_database(db).ok

    def boom(*args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr("builtins.open", boom)
    result = check_database(db)
    assert not result.ok
    assert result.hint


def test_disk_reports_free_space(tmp_path):
    result = check_disk(tmp_path)
    assert result.ok
    assert "剩余" in result.detail


def test_port_free_and_owned_by_self():
    from ATRI.selfcheck import check_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    assert check_port("127.0.0.1", free_port).ok

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        in_use = listener.getsockname()[1]
        result = check_port("127.0.0.1", in_use)
    assert result.ok


def test_format_results_shows_hint_only_on_failure():
    results = [
        CheckResult("Python", True, "3.12.6"),
        CheckResult("端口", False, "已被占用", "换一个端口"),
        CheckResult("模型槽位", True, "未初始化", skipped=True),
    ]
    text = format_results(results)
    assert "✅ Python" in text
    assert "❌ 端口" in text
    assert "→ 换一个端口" in text
    assert "⏭ 模型槽位" in text
    cli = format_results(results, emoji=False)
    assert "[OK]" in cli and "[FAIL]" in cli and "[SKIP]" in cli


def test_models_check_uses_snapshot(monkeypatch):
    from ATRI.selfcheck import check_models
    from ATRI.system.agent.agent import model_health

    snapshot = types.SimpleNamespace(
        get=lambda key, default=None: {
            "ok": True,
            "missingRequired": [],
            "groups": [
                {
                    "items": [
                        {"slot": "think", "ok": True},
                        {"slot": "chat", "ok": False},
                    ]
                }
            ],
        }.get(key, default)
    )
    monkeypatch.setattr(model_health, "health_snapshot", lambda: snapshot)
    result = check_models()
    assert result.ok
    assert "1/2" in result.detail
