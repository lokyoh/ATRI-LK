"""T3：requires_plugins 与 S11 共用校验、商店条目归一与静态安装检查。"""

from __future__ import annotations

from pathlib import Path


def _compat():
    from ATRI.system.plugin_store import compat

    return compat


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


def _verify():
    from ATRI.system.plugin_store import verify

    return verify


def test_requirement_parses_requires_plugins():
    requirement = _compat().PluginRequirement.from_mapping(
        {
            "requires": "0.25",
            "requires_plugins": {"lkfarm": ">=1.2.0", "webapi": ""},
        }
    )

    assert requirement.framework == "0.25"
    assert [(dep.name, dep.constraint) for dep in requirement.plugins] == [
        ("lkfarm", ">=1.2.0"),
        ("webapi", ""),
    ]
    assert requirement.plugin_error == ""
    assert requirement.declared is True


def test_requirement_records_invalid_requires_plugins():
    requirement = _compat().PluginRequirement.from_mapping(
        {"requires": "0.25", "requires_plugins": {"lkfarm": ">>1.0"}}
    )

    assert requirement.plugins == ()
    assert "requires_plugins" in requirement.plugin_error
    result = _compat().check(requirement)
    assert result.ok is False
    assert result.status == "dependencies"
    assert "requires_plugins" in result.reason


def test_compat_check_combines_core_and_plugin_dependencies():
    requirement = _compat().PluginRequirement.from_mapping(
        {
            "requires": "0.25",
            "requires_plugins": {"lkfarm": ">=2.0", "ghost": ""},
        }
    )

    result = _compat().check(requirement, installed={"lkfarm": "1.5", "other": "1.0"})

    assert result.ok is False
    assert result.status == "dependencies"
    assert "lkfarm 的版本 1.5 不满足要求 >=2.0" in result.reason
    assert "缺少依赖插件 ghost" in result.reason


def test_compat_check_keeps_framework_status_when_plugin_deps_ok():
    requirement = _compat().PluginRequirement.from_mapping(
        {"requires": "0.25", "requires_plugins": {"lkfarm": ">=1.0"}}
    )

    result = _compat().check(requirement, installed={"lkfarm": "1.2"})

    assert result.ok is True
    assert result.status == "supported"
    assert result.reason == ""


def test_entry_and_normalize_include_requires_plugins():
    data = _entries().normalize_entry(
        "演示",
        {
            "path": "plugins.demo",
            "requires": "0.25",
            "requires_plugins": ["farm>=1.0", "web"],
        },
    )

    assert data["requires_plugins"] == {"farm": ">=1.0", "web": ""}
    entry = _entries().PluginEntry.from_mapping("演示", data)
    assert entry.requires_plugins == {"farm": ">=1.0", "web": ""}
    assert [dep.name for dep in entry.requirement.plugins] == ["farm", "web"]


def test_repo_entry_ignores_index_requires_plugins():
    data = _entries().normalize_entry(
        "仓库插件",
        {
            "repo": "https://github.com/x/y",
            "requires_plugins": {"farm": ">=1.0"},
        },
    )

    assert "requires_plugins" not in data
    entry = _entries().PluginEntry.from_mapping("仓库插件", data)
    assert entry.requires_plugins == {}
    assert entry.requirement.plugins == ()


def test_meta_override_accepts_requires_plugins(tmp_path, monkeypatch):
    from ATRI import plugin_meta

    monkeypatch.setattr(plugin_meta, "META_FILE", tmp_path / "plugin_meta.json")

    saved = plugin_meta.update_meta_override(
        "演示", {"requires_plugins": {"farm": ">=1.0"}}
    )

    assert saved["requires_plugins"] == {"farm": ">=1.0"}
    assert plugin_meta.load_meta_overrides()["演示"]["requires_plugins"] == {
        "farm": ">=1.0"
    }
    merged = plugin_meta.apply_meta_override("演示", {"requires_plugins": {}})
    assert merged["requires_plugins"] == {"farm": ">=1.0"}


def test_verify_rejects_bad_requires_plugins(tmp_path):
    plugin = tmp_path / "demo"
    plugin.mkdir()
    (plugin / "__init__.py").write_text("x = 1\n", encoding="utf-8")
    (plugin / "meta.yml").write_text(
        "name: demo\nversion: 1.0.0\nrequires_plugins:\n  farm: '>>1.0'\n",
        encoding="utf-8",
    )

    problems = _verify().validate_plugin_files(Path(plugin), True)

    assert any("requires_plugins" in problem for problem in problems)
