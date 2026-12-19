import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

import pytest

# ------------------------------------------------------------ T1 加载结果可见


def test_plugin_load_report_shape():
    from ATRI import load

    report = load.plugin_load_report()

    assert report, "启动后应至少记录系统插件的加载结果"
    for item in report:
        assert {"name", "module", "source", "status", "error"} <= set(item)
        assert item["status"] in {"loaded", "failed"}
    assert load.plugin_load_failures() == [
        item for item in report if item["status"] == "failed"
    ]


def test_load_tree_records_failure_without_stopping_others():
    from ATRI import load

    base = Path("tests/_probe_plugins")
    shutil.rmtree(base, ignore_errors=True)
    (base / "good").mkdir(parents=True)
    (base / "good" / "__init__.py").write_text("", encoding="utf-8")
    (base / "broken").mkdir(parents=True)
    (base / "broken" / "__init__.py").write_text(
        "raise RuntimeError('probe boom')\n", encoding="utf-8"
    )
    try:
        load._load_tree(str(base), "probe")
        report = {
            item["name"]: item
            for item in load.plugin_load_report()
            if item["source"] == "probe"
        }

        assert report["good"]["status"] == "loaded"
        assert report["broken"]["status"] == "failed"
        assert "probe boom" in report["broken"]["error"]
    finally:
        shutil.rmtree(base, ignore_errors=True)
        for name in list(sys.modules):
            if name.startswith("tests._probe_plugins"):
                sys.modules.pop(name, None)


# ------------------------------------------------------------ S12 插件级日志


def test_plugin_logger_names_and_filters():
    from ATRI.log import (
        PLUGIN_LOG_EXTRA,
        LoguruNameDealer,
        get_plugin_logger,
        log,
        set_plugin_level,
    )

    records: list[dict] = []
    sink = log.add(
        lambda message: records.append(message.record),
        level="DEBUG",
        filter=LoguruNameDealer(min_level="INFO"),
        format="{message}",
    )
    try:
        get_plugin_logger("demo").info("hello")
        get_plugin_logger("demo").debug("hidden")

        assert [item["message"] for item in records] == ["hello"]
        assert records[0]["name"] == "plugin.demo"
        assert records[0]["extra"][PLUGIN_LOG_EXTRA] == "demo"

        set_plugin_level("demo", "DEBUG")
        get_plugin_logger("demo").debug("shown")
        get_plugin_logger("other").debug("nope")

        messages = [item["message"] for item in records]
        assert "shown" in messages
        assert "nope" not in messages
    finally:
        log.remove(sink)
        set_plugin_level("demo", None)


def test_set_plugin_level_rejects_unknown_level():
    from ATRI.log import set_plugin_level

    with pytest.raises(ValueError):
        set_plugin_level("demo", "NOT_A_LEVEL")


def test_log_entry_serializes_plugin_field():
    from ATRI.system.webapi.api.logs.log_manager import LogEntry
    from ATRI.system.webapi.api.logs.logs import _serialize

    entry = LogEntry(time=datetime.now(), level="INFO", text="x", plugin="demo")
    parsed = json.loads(_serialize(entry))

    assert parsed["plugin"] == "demo"
