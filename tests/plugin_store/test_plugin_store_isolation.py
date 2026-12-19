"""插件依赖隔离（S13）：私有目录、安装落点、回落与卸载。

四条口径：

1. 依赖装进 ``plugins/<name>/.site-packages``，不覆盖主环境；
2. 加载前把该目录插到 ``sys.path`` 最前；
3. 迁移期主环境已有的包照常回落，只记 warning；
4. 卸载时私有目录随插件删除，不再动主环境。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest


def _load():
    from ATRI import load

    return load


def _deps():
    from ATRI.system.plugin_store import deps

    return deps


def _package_manager():
    from ATRI.utils import package_manager

    return package_manager


def _fake_dist(site: Path, name: str, version: str = "1.0") -> Path:
    """造一个 pip 装出来的 dist-info 目录，供 ``importlib.metadata`` 读取。"""
    dist = site / f"{name}-{version}.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        encoding="utf-8",
    )
    return dist


# ------------------------------------------------------------- 路径与 sys.path


def test_plugin_site_packages_lives_inside_plugin_dir(tmp_path):
    plugin_dir = tmp_path / "plugins" / "demo"

    site = _load().plugin_site_packages(plugin_dir)

    assert site == plugin_dir / ".site-packages"


def test_activate_puts_site_packages_first_and_is_idempotent(tmp_path):
    load = _load()
    plugin_dir = tmp_path / "plugins" / "demo"
    site = load.plugin_site_packages(plugin_dir)
    site.mkdir(parents=True)

    assert load.activate_plugin_site_packages(plugin_dir) == site
    assert sys.path[0] == str(site)

    load.activate_plugin_site_packages(plugin_dir)
    assert sys.path.count(str(site)) == 1, "重复激活不能把同一条路径插两次"

    load.deactivate_plugin_site_packages(plugin_dir)
    assert str(site) not in sys.path


def test_activate_returns_none_without_site_packages(tmp_path):
    load = _load()
    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)

    assert load.activate_plugin_site_packages(plugin_dir) is None


def test_deactivate_is_safe_when_not_activated(tmp_path):
    load = _load()

    load.deactivate_plugin_site_packages(tmp_path / "plugins" / "demo")


@pytest.mark.parametrize(
    ("directory", "module", "expected"),
    [
        ("plugins", "plugins.demo", Path("plugins") / "demo"),
        ("plugins/rss", "plugins.rss", Path("plugins") / "rss"),
        ("ATRI/system", "ATRI.system.foo", Path("ATRI") / "system" / "foo"),
    ],
)
def test_plugin_dir_matches_module(directory, module, expected):
    assert _load()._plugin_dir_for(directory, module) == expected


# ------------------------------------------------------------- 已装依赖识别


def test_canonical_package_name_treats_separators_alike():
    canonical = _load().canonical_package_name

    assert canonical("My_Pkg") == canonical("my-pkg") == "my-pkg"


def test_installed_in_site_reads_dist_info(tmp_path):
    site = tmp_path / ".site-packages"
    _fake_dist(site, "Demo_Pkg")

    installed = _load().installed_in_site(site)

    assert "demo-pkg" in installed


def test_installed_in_site_missing_dir_is_empty(tmp_path):
    assert _load().installed_in_site(tmp_path / "nope") == set()


# ------------------------------------------------------------- pip 落点


def test_pip_install_targets_plugin_dir(tmp_path):
    site = tmp_path / "plugins" / "demo" / ".site-packages"

    args = _deps().pip_install_args(tmp_path / "requirements.txt", site)

    assert "--target" in args
    assert args[args.index("--target") + 1] == str(site)
    assert sys.executable == args[0]


def test_pip_install_without_target_keeps_legacy_shape(tmp_path):
    args = _deps().pip_install_args(tmp_path / "requirements.txt")

    assert "--target" not in args


def test_package_manager_builds_target_command(tmp_path, monkeypatch):
    pm = _package_manager().PackageManager()
    seen = []

    def fake_run(command):
        seen.append(command)
        return True, "ok"

    monkeypatch.setattr(pm, "_run_command", fake_run)
    site = tmp_path / ".site-packages"

    ok, _ = pm.install_requirements(tmp_path / "requirements.txt", target=site)

    assert ok is True
    assert "--target" in seen[0]
    assert str(site) in seen[0]
    assert "--upgrade" in seen[0]


# ------------------------------------------------------------- 启动扫描


def _prepare_plugin(tmp_path, requirements: str) -> Path:
    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "requirements.txt").write_text(requirements, encoding="utf-8")
    return plugin_dir


def test_scan_skips_packages_already_in_private_dir(tmp_path, monkeypatch):
    load = _load()
    plugin_dir = _prepare_plugin(tmp_path, "demo-pkg>=1.0\n")
    _fake_dist(load.plugin_site_packages(plugin_dir), "demo-pkg")
    host_checks = []
    monkeypatch.setattr(
        load, "host_has_package", lambda name: host_checks.append(name) or True
    )

    declared, missing = load._scan_requirements(plugin_dir)

    assert declared == ["demo-pkg"]
    assert missing == []
    assert host_checks == [], "私有目录已有就不该再查主环境"


def test_scan_falls_back_to_host_without_installing(tmp_path, monkeypatch):
    load = _load()
    plugin_dir = _prepare_plugin(tmp_path, "demo-pkg>=1.0\n")
    warnings = []
    monkeypatch.setattr(load, "host_has_package", lambda name: True)
    monkeypatch.setattr(load.log, "warning", warnings.append)

    _, missing = load._scan_requirements(plugin_dir)

    assert missing == []
    assert warnings and "回落" in warnings[0]


def test_scan_collects_truly_missing_packages(tmp_path, monkeypatch):
    load = _load()
    plugin_dir = _prepare_plugin(tmp_path, "demo-pkg>=1.0\n# 注释\n")
    monkeypatch.setattr(load, "host_has_package", lambda name: False)

    _, missing = load._scan_requirements(plugin_dir)

    assert missing == ["demo-pkg"]


def test_load_plugins_installs_into_private_dir(tmp_path, monkeypatch):
    load = _load()
    _prepare_plugin(tmp_path, "demo-pkg>=1.0\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(load, "host_has_package", lambda name: False)
    monkeypatch.setattr(load, "_load_tree", lambda *args: None)
    calls = []

    class _FakePM:
        def install_requirements(self, req_path, target=None):
            calls.append((Path(req_path), Path(target)))
            return True, "ok"

    monkeypatch.setattr(load, "PackageManager", _FakePM)

    load.load_plugins()

    assert calls == [
        (
            Path("plugins") / "demo" / "requirements.txt",
            Path("plugins") / "demo" / ".site-packages",
        )
    ]
    assert load.package_requirements["demo-pkg"] == ["demo"]


def test_load_plugins_skips_install_when_host_has_package(tmp_path, monkeypatch):
    load = _load()
    _prepare_plugin(tmp_path, "demo-pkg>=1.0\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(load, "host_has_package", lambda name: True)
    monkeypatch.setattr(load, "_load_tree", lambda *args: None)
    calls = []
    monkeypatch.setattr(
        load,
        "PackageManager",
        lambda: type(
            "FakePM",
            (),
            {"install_requirements": lambda self, *a, **k: calls.append(1)},
        )(),
    )

    load.load_plugins()

    assert calls == []


# ------------------------------------------------------------- 卸载


def test_uninstall_removes_private_dir_only(tmp_path, monkeypatch):
    deps = _deps()
    load = _load()
    plugin_dir = tmp_path / "plugins" / "demo"
    site = load.plugin_site_packages(plugin_dir)
    site.mkdir(parents=True)
    (site / "demo_pkg.py").write_text("value = 1\n", encoding="utf-8")
    (plugin_dir / "requirements.txt").write_text("demo-pkg>=1.0\n", encoding="utf-8")

    host_calls = []
    monkeypatch.setattr(
        deps,
        "PackageManager",
        lambda: type(
            "FakePM",
            (),
            {"uninstall": lambda self, packages: host_calls.append(packages)},
        )(),
    )

    deps.uninstall_package(plugin_dir)

    assert not site.exists()
    assert host_calls == [], "私有依赖不该再去卸主环境"


def test_uninstall_legacy_plugin_still_uses_host_bookkeeping(tmp_path, monkeypatch):
    deps = _deps()
    load = _load()
    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "requirements.txt").write_text("demo-pkg>=1.0\n", encoding="utf-8")
    monkeypatch.setattr(
        load, "package_requirements", {"demo-pkg": ["demo"]}, raising=False
    )
    host_calls = []
    monkeypatch.setattr(
        deps,
        "PackageManager",
        lambda: type(
            "FakePM",
            (),
            {"uninstall": lambda self, packages: host_calls.append(packages)},
        )(),
    )

    deps.uninstall_package(plugin_dir)

    assert host_calls == [["demo-pkg"]]


# ------------------------------------------------------------- 运行时重载


def _stub_runtime(monkeypatch, tmp_path):
    from ATRI.system.plugin_store import runtime

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        runtime.PluginRuntimeManager,
        "resolve_plugin_name",
        staticmethod(lambda name: "plugins.demo"),
    )
    monkeypatch.setattr(
        runtime.service.ServiceTools,
        "get_service",
        staticmethod(lambda name: None),
        raising=False,
    )
    monkeypatch.setattr(runtime.service.ServiceTools, "service_list", {}, raising=False)
    return runtime


def test_reload_activates_private_dir_before_import(tmp_path, monkeypatch):
    runtime = _stub_runtime(monkeypatch, tmp_path)
    site = Path("plugins") / "demo" / ".site-packages"
    site.mkdir(parents=True)
    loaded = []

    async def fake_unload(_name):
        return None

    monkeypatch.setattr(
        runtime.PluginRuntimeManager, "unload_plugin", staticmethod(fake_unload)
    )
    monkeypatch.setattr(runtime.nonebot, "load_plugin", loaded.append)
    monkeypatch.setattr(runtime.importlib, "import_module", lambda name: object())

    asyncio.run(runtime.PluginRuntimeManager.reload_plugin("演示"))

    assert loaded == ["plugins.demo"]
    assert sys.path[0] == str(site)


def test_unload_removes_private_dir_from_path(tmp_path, monkeypatch):
    runtime = _stub_runtime(monkeypatch, tmp_path)
    site = Path("plugins") / "demo" / ".site-packages"
    site.mkdir(parents=True)
    sys.path.insert(0, str(site))

    asyncio.run(runtime.PluginRuntimeManager.unload_plugin("演示"))

    assert str(site) not in sys.path
