import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _deps():
    from ATRI import plugin_deps

    return plugin_deps


# ------------------------------------------------------------ 声明与约束


def test_parse_requires_plugins_accepts_mapping_and_list():
    deps = _deps()

    from_mapping = deps.parse_requires_plugins(
        {"lkfarm": ">=1.2.0, <2.0", "webapi": "", "demo": None}
    )
    assert [(d.name, d.constraint) for d in from_mapping] == [
        ("lkfarm", ">=1.2.0, <2.0"),
        ("webapi", ""),
        ("demo", ""),
    ]

    from_list = deps.parse_requires_plugins(["lkfarm>=1.2.0", "webapi"])
    assert [(d.name, d.constraint) for d in from_list] == [
        ("lkfarm", ">=1.2.0"),
        ("webapi", ""),
    ]
    assert deps.normalize_requires_plugins({"demo": "*"}) == {"demo": ""}


@pytest.mark.parametrize(
    "value",
    [
        {"demo": ">>1.0"},
        {"demo": True},
        {"": "1.0"},
        ["demo>=1.0", "demo<2.0"],
        [123],
        123,
    ],
)
def test_parse_requires_plugins_rejects_invalid(value):
    with pytest.raises(ValueError):
        _deps().parse_requires_plugins(value)


@pytest.mark.parametrize(
    ("version", "constraint", "expected"),
    [
        ("1.2.0", "", True),
        ("1.2.0", "*", True),
        ("1.2.0", "1.2", True),
        ("1.2.0", "1.2.0", True),
        ("1.2.0", "==1.2", True),
        ("1.2.0", "!=1.1", True),
        ("1.2.0", "!=1.2.0", False),
        ("1.2.0", ">=1.2.0", True),
        ("1.2.0", ">=1.2.1", False),
        ("1.2.0", "<1.2.1", True),
        ("1.2.0", ">1.2.0", False),
        ("1.2.0", "<=1.2.0", True),
        ("1.2.5", ">=1.2.0, <1.3.0", True),
        ("1.3.0", ">=1.2.0, <1.3.0", False),
        ("1.9.0", "~=1.2", True),
        ("2.0.0", "~=1.2", False),
        ("1.2.9", "~=1.2.3", True),
        ("1.3.0", "~=1.2.3", False),
        ("bad", ">=1.0", False),
        ("bad", "", True),
    ],
)
def test_satisfies(version, constraint, expected):
    assert _deps().satisfies(version, constraint) is expected


def test_check_dependencies_reports_missing_unknown_and_mismatch():
    deps = _deps()
    dependencies = deps.parse_requires_plugins(
        {"farm": ">=2.0", "web": "", "agent": ">=1.0"}
    )

    missing = deps.check_dependencies(dependencies, {})
    assert not missing.ok
    assert "缺少依赖插件 farm" in missing.reason
    assert "缺少依赖插件 agent" in missing.reason
    assert "缺少依赖插件 web" in missing.reason

    mismatch = deps.check_dependencies(
        dependencies, {"farm": "1.0", "web": None, "agent": ""}
    )
    assert not mismatch.ok
    assert "farm 的版本 1.0 不满足要求 >=2.0" in mismatch.reason
    assert "无法读取依赖插件 agent 的版本" in mismatch.reason
    assert "web" not in mismatch.reason

    ok = deps.check_dependencies(dependencies, {"farm": "2.1", "web": "", "agent": "1"})
    assert ok.ok and ok.reason == ""


def test_installed_plugin_versions_expands_service_aliases(monkeypatch):
    from ATRI import service

    fake = {
        "演示": SimpleNamespace(
            service="演示",
            module_name="ATRI.system.demo.user",
            _version="1.2.3",
        ),
        "外部": SimpleNamespace(
            service="外部",
            module_name="plugins.demo_ext",
            _version="0.9.0",
        ),
    }
    monkeypatch.setattr(service.ServiceTools, "service_list", fake)

    versions = _deps().installed_plugin_versions()
    assert versions["演示"] == "1.2.3"
    assert versions["demo"] == "1.2.3"
    assert versions["ATRI.system.demo"] == "1.2.3"
    assert versions["ATRI.system.demo.user"] == "1.2.3"
    assert versions["demo_ext"] == "0.9.0"
    assert versions["plugins.demo_ext"] == "0.9.0"
    assert _deps().service_version_for_module("ATRI.system.demo") == "1.2.3"
    assert _deps().service_version_for_module("plugins.demo_ext") == "0.9.0"


# ------------------------------------------------------------ 加载计划


def test_plan_load_order_topological_and_stable():
    deps = _deps()
    nodes = {
        "a": deps.PluginNode(
            "a",
            "plugins.a",
            dependencies=deps.parse_requires_plugins({"b": ">=1.0"}),
        ),
        "b": deps.PluginNode("b", "plugins.b"),
        "c": deps.PluginNode(
            "c",
            "plugins.c",
            dependencies=deps.parse_requires_plugins({"a": ""}),
        ),
        "z": deps.PluginNode("z", "plugins.z"),
    }

    plan = deps.plan_load_order(nodes)

    assert plan.failures == {}
    assert plan.order == ("b", "a", "c", "z")
    assert plan.resolved["c"]["a"] == "a"


def test_plan_load_order_resolves_aliases_and_external_dependencie():
    deps = _deps()
    nodes = {
        "farm": deps.PluginNode(
            "farm",
            "ATRI.system.lkfarm",
            aliases=("农场",),
        ),
        "app": deps.PluginNode(
            "app",
            "plugins.app",
            aliases=("应用",),
            dependencies=deps.parse_requires_plugins(
                {"ATRI.system.lkfarm": "", "webapi": ""}
            ),
        ),
    }

    plan = deps.plan_load_order(nodes, external={"webapi": "1.0"})

    assert plan.failures == {}
    assert plan.order == ("farm", "app")
    assert plan.resolved["app"]["ATRI.system.lkfarm"] == "farm"
    assert plan.resolved["app"]["webapi"] is None


def test_plan_load_order_reports_missing_ambiguous_and_cycles():
    deps = _deps()
    nodes = {
        "missing": deps.PluginNode(
            "missing",
            "plugins.missing",
            dependencies=deps.parse_requires_plugins({"ghost": ""}),
        ),
        "self": deps.PluginNode(
            "self",
            "plugins.self",
            dependencies=deps.parse_requires_plugins({"self": ""}),
        ),
        "x": deps.PluginNode(
            "x",
            "plugins.x",
            dependencies=deps.parse_requires_plugins({"y": ""}),
        ),
        "y": deps.PluginNode(
            "y",
            "plugins.y",
            dependencies=deps.parse_requires_plugins({"x": ""}),
        ),
        "down": deps.PluginNode(
            "down",
            "plugins.down",
            dependencies=deps.parse_requires_plugins({"x": ""}),
        ),
        "one": deps.PluginNode("one", "plugins.one", aliases=("同名",)),
        "two": deps.PluginNode("two", "plugins.two", aliases=("同名",)),
        "amb": deps.PluginNode(
            "amb",
            "plugins.amb",
            dependencies=deps.parse_requires_plugins({"同名": ""}),
        ),
        "ok": deps.PluginNode("ok", "plugins.ok"),
    }

    plan = deps.plan_load_order(nodes)

    assert plan.order == ("ok", "one", "two")
    assert "缺少依赖插件 ghost" in plan.failures["missing"]
    assert "循环依赖：self -> self" in plan.failures["self"]
    assert "循环依赖" in plan.failures["x"]
    assert "循环依赖" in plan.failures["y"]
    assert "依赖插件 x 未能加载" in plan.failures["down"]
    assert "有歧义" in plan.failures["amb"]


# ------------------------------------------------------------ 加载器集成


def _make_plugin(
    root: Path,
    name: str,
    *,
    version: str = "1.0.0",
    requires_plugins: str = "",
    body: str = "",
) -> Path:
    plugin = root / name
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text(body, encoding="utf-8")
    meta = f"name: {name}\nversion: {version}\nrequires: '0.25'\n"
    if requires_plugins:
        meta += requires_plugins
    (plugin / "meta.yml").write_text(meta, encoding="utf-8")
    return plugin


def _cleanup_probe(base: Path, source: str, marker: str):
    from ATRI import load

    shutil.rmtree(base, ignore_errors=True)
    prefix = ".".join(base.parts)
    for name in list(sys.modules):
        if name == prefix or name.startswith(f"{prefix}."):
            sys.modules.pop(name, None)
    for module in [
        key for key, value in load._LOAD_REPORT.items() if value.source == source
    ]:
        load._LOAD_REPORT.pop(module, None)
    import builtins

    if hasattr(builtins, marker):
        delattr(builtins, marker)


def test_load_tree_honors_dependency_order_and_versions():
    from ATRI import load

    base = Path("tests/_probe_plugin_deps_order")
    source = "probe-deps-order"
    marker = "_probe_plugin_deps_order"
    _cleanup_probe(base, source, marker)
    _make_plugin(
        base,
        "dep",
        version="1.2.0",
        body=(
            "import builtins\n"
            f"builtins.__dict__.setdefault({marker!r}, []).append('dep')\n"
        ),
    )
    _make_plugin(
        base,
        "app",
        version="1.0.0",
        requires_plugins="requires_plugins:\n  dep: '>=1.0.0'\n",
        body=(
            "import builtins\n"
            f"builtins.__dict__.setdefault({marker!r}, []).append('app')\n"
        ),
    )
    import builtins

    try:
        load._load_tree(str(base), source)
        report = {
            item["name"]: item
            for item in load.plugin_load_report()
            if item["source"] == source
        }

        assert getattr(builtins, marker) == ["dep", "app"]
        assert report["dep"]["status"] == "loaded"
        assert report["app"]["status"] == "loaded"
    finally:
        _cleanup_probe(base, source, marker)


def test_load_tree_isolates_dependency_and_cycle_failures():
    from ATRI import load

    base = Path("tests/_probe_plugin_deps_fail")
    source = "probe-deps-fail"
    marker = "_probe_plugin_deps_fail"
    _cleanup_probe(base, source, marker)
    append = (
        "import builtins\n"
        f"builtins.__dict__.setdefault({marker!r}, []).append(__name__)\n"
    )
    _make_plugin(base, "oldbase", version="1.0.0", body=append)
    _make_plugin(
        base,
        "needsnew",
        requires_plugins="requires_plugins:\n  oldbase: '>=2.0.0'\n",
        body=append,
    )
    _make_plugin(
        base,
        "needsold",
        requires_plugins="requires_plugins:\n  oldbase: '>=1.0.0'\n",
        body=append,
    )
    _make_plugin(
        base,
        "missing",
        requires_plugins="requires_plugins:\n  ghost: ''\n",
        body=append,
    )
    _make_plugin(
        base,
        "cyclea",
        requires_plugins="requires_plugins:\n  cycleb: ''\n",
        body=append,
    )
    _make_plugin(
        base,
        "cycleb",
        requires_plugins="requires_plugins:\n  cyclea: ''\n",
        body=append,
    )
    _make_plugin(
        base, "down", requires_plugins="requires_plugins:\n  cyclea: ''\n", body=append
    )
    _make_plugin(
        base,
        "selfdep",
        requires_plugins="requires_plugins:\n  selfdep: ''\n",
        body=append,
    )
    _make_plugin(
        base,
        "badmeta",
        requires_plugins="requires_plugins:\n  dep: '>>>1'\n",
        body=append,
    )
    _make_plugin(base, "ok", body=append)
    import builtins

    try:
        load._load_tree(str(base), source)
        report = {
            item["name"]: item
            for item in load.plugin_load_report()
            if item["source"] == source
        }

        assert report["ok"]["status"] == "loaded"
        assert report["oldbase"]["status"] == "loaded"
        assert report["needsold"]["status"] == "loaded"
        assert report["needsnew"]["status"] == "failed"
        assert "1.0.0" in report["needsnew"]["error"]
        assert ">=2.0.0" in report["needsnew"]["error"]
        assert report["missing"]["status"] == "failed"
        assert "缺少依赖插件 ghost" in report["missing"]["error"]
        assert report["cyclea"]["status"] == "failed"
        assert "循环依赖" in report["cyclea"]["error"]
        assert report["cycleb"]["status"] == "failed"
        assert report["down"]["status"] == "failed"
        assert "依赖插件 cyclea 未能加载" in report["down"]["error"]
        assert report["selfdep"]["status"] == "failed"
        assert "循环依赖" in report["selfdep"]["error"]
        assert report["badmeta"]["status"] == "failed"
        assert "requires_plugins" in report["badmeta"]["error"]
        loaded_modules = getattr(builtins, marker)
        assert not any("cycle" in name or "missing" in name for name in loaded_modules)
    finally:
        _cleanup_probe(base, source, marker)


def test_load_plugin_with_report_checks_requires_plugins(tmp_path):
    from ATRI import load

    base = Path("tests/_probe_single_dep")
    source = "single-deps"
    marker = "_probe_single_dep_marker"
    _cleanup_probe(base, source, marker)
    plugin = base / "child"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text(
        "raise RuntimeError('should not import')\n", encoding="utf-8"
    )
    (plugin / "meta.yml").write_text(
        "name: child\nversion: 1.0.0\nrequires: '0.25'\n"
        "requires_plugins:\n  ghost: '>=1.0.0'\n",
        encoding="utf-8",
    )

    try:
        with pytest.raises(RuntimeError) as exc:
            load.load_plugin_with_report("child", "tests._probe_single_dep.child")
        assert "缺少依赖插件 ghost" in str(exc.value)
        report = {item["module"]: item for item in load.plugin_load_report()}
        record = report["tests._probe_single_dep.child"]
        assert record["status"] == "failed"
        assert "缺少依赖插件 ghost" in record["error"]
    finally:
        _cleanup_probe(base, source, marker)
        load._LOAD_REPORT.pop("tests._probe_single_dep.child", None)
