"""命令级管理（S14）：开关、别名、冲突与 reload。

状态统一落在 ``data/config/commands.json``，这里用临时文件与不存在的服务名
验证：

- 注册时读取已保存的开关 / 别名；
- 改动写盘，并能通过 ``describe()`` / ``conflicts()`` 查询；
- 外部改文件后 ``reload()`` 生效；
- 开关通过规则实时判断，不需要重建 matcher。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from ATRI.command_manager import CommandRegistry


@pytest.fixture
def registry(tmp_path):
    return CommandRegistry(tmp_path / "commands.json")


def _write(registry, services: dict) -> None:
    registry.path.write_text(
        json.dumps({"services": services}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _read(registry) -> dict:
    return json.loads(registry.path.read_text(encoding="utf-8"))


def test_register_reads_saved_state(registry):
    _write(registry, {"演示": {"菜单": {"enabled": False, "aliases": ["menu"]}}})

    entry = registry.register("演示", ("菜单",), "获取菜单", ["菜单"])

    assert entry.enabled is False
    assert entry.aliases == ["menu"]


def test_set_enabled_persists_and_updates_describe(registry):
    entry = registry.register("演示", ("菜单",), "获取菜单", [])
    assert entry.enabled is True

    registry.set_enabled("演示", "菜单", False)

    saved = _read(registry)["services"]["演示"]["菜单"]
    assert saved["enabled"] is False
    assert registry.describe()[0]["enabled"] is False


def test_set_aliases_normalizes_and_rejects_whitespace(registry):
    entry = registry.register("演示", ("菜单",), "获取菜单", ["menu"])

    registry.set_aliases("演示", "菜单", ["menu", "菜单", " help ", "menu"])
    assert entry.aliases == ["menu", "help"]

    with pytest.raises(ValueError):
        registry.set_aliases("演示", "菜单", ["bad alias"])
    assert entry.aliases == ["menu", "help"]


def test_update_unknown_command_raises(registry):
    with pytest.raises(ValueError):
        registry.set_enabled("不存在", "命令", False)


def test_conflicts_reports_same_name_across_services(registry):
    registry.register("演示一", ("菜单",), "", ["help"])
    registry.register("演示二", ("帮助",), "", ["help"])
    registry.register("演示三", ("查询",), "", [])

    conflicts = {item["name"]: item for item in registry.conflicts()}

    assert "help" in conflicts
    assert conflicts["help"]["owners"] == ["演示一:菜单", "演示二:帮助"]
    assert "查询" not in conflicts


def test_reload_applies_external_file_change(registry):
    entry = registry.register("演示", ("菜单",), "获取菜单", ["menu"])
    _write(registry, {"演示": {"菜单": {"enabled": False, "aliases": ["m"]}}})

    registry.reload()

    assert entry.enabled is False
    assert entry.aliases == ["m"]


def test_reload_without_entry_restores_defaults(registry):
    registry.register("演示", ("菜单",), "获取菜单", ["menu"])
    registry.set_enabled("演示", "菜单", False)
    _write(registry, {"演示": {}})

    registry.reload()

    entry = registry.get("演示", "菜单")
    assert entry is not None
    assert entry.enabled is True
    assert entry.aliases == ["menu"]


def test_reset_restores_default_aliases(registry):
    entry = registry.register("演示", ("菜单",), "获取菜单", ["menu"])
    registry.set_enabled("演示", "菜单", False)
    registry.set_aliases("演示", "菜单", ["other"])

    registry.reset("演示", "菜单")

    assert entry.enabled is True
    assert entry.aliases == ["menu"]
    assert _read(registry)["services"]["演示"]["菜单"] == {
        "enabled": True,
        "aliases": ["menu"],
    }


def test_configure_switches_state_file(registry, tmp_path):
    first = registry.register("演示", ("菜单",), "获取菜单", ["menu"])
    other = tmp_path / "other" / "commands.json"
    other.parent.mkdir()
    other.write_text(
        json.dumps({"services": {"演示": {"菜单": {"enabled": False}}}}),
        encoding="utf-8",
    )

    registry.configure(other)

    assert registry.path == other
    assert first.enabled is False


def test_enabled_rule_reads_latest_state(registry):
    entry = registry.register("演示", ("菜单",), "获取菜单", [])
    rule = registry.build_rule(entry)
    checks = [
        checker.call
        for checker in rule.checkers
        if getattr(getattr(checker, "call", None), "__name__", "") == "_check"
    ]
    assert checks, "规则里应包含开关检查"

    assert asyncio.run(checks[0]()) is True
    registry.set_enabled("演示", "菜单", False)
    assert asyncio.run(checks[0]()) is False
