"""插件安装契约（S11）：元数据新字段 + 版本不兼容硬拦截 + force 绕过。

四条口径：

1. ``requires`` 与旧 ``framework`` 等价；``lkapi`` / ``requires_lkapi`` 已弃用；
2. ``short_desc`` / ``icon`` / ``links`` / ``platforms`` 可缺省；
3. 显式声明且不兼容时拒绝安装 / 更新，报错里给出原因与 ``-f`` 提示；
4. ``force=True`` 仍然放行，未声明版本的老插件照常安装。
"""

from __future__ import annotations

import asyncio

import pytest


def _compat():
    from ATRI.system.plugin_store import compat

    return compat


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


# ---------------------------------------------------------------- 版本声明


def test_requirement_accepts_requires_field():
    requirement = _compat().PluginRequirement.from_mapping({"requires": "0.30"})

    assert requirement.framework == "0.30"


def test_requirement_prefers_requires_over_framework():
    requirement = _compat().PluginRequirement.from_mapping(
        {"requires": "0.30", "framework": "0.24"}
    )

    assert requirement.framework == "0.30"


def test_requirement_legacy_framework_still_works():
    requirement = _compat().PluginRequirement.from_mapping({"framework": "0.24"})

    assert requirement.framework == "0.24"


def test_requirement_ignores_deprecated_lkapi_fields():
    requirement = _compat().PluginRequirement.from_mapping(
        {"requires": "0.30", "requires_lkapi": 5, "lkapi": 2}
    )

    assert requirement.framework == "0.30"
    assert not hasattr(requirement, "lkapi")


# ---------------------------------------------------------------- 元数据


def test_plugin_entry_reads_metadata_fields():
    entry = _entries().PluginEntry.from_mapping(
        "演示",
        {
            "docs": "完整描述",
            "short_desc": "一句话",
            "icon": "https://example.com/icon.png",
            "links": {"homepage": "https://example.com", "issues": " "},
            "platforms": ["qq", " onebot ", ""],
        },
    )

    assert entry.short_desc == "一句话"
    assert entry.icon == "https://example.com/icon.png"
    assert entry.links == {"homepage": "https://example.com"}
    assert entry.platforms == ["qq", "onebot"]


def test_plugin_entry_defaults_metadata_to_empty():
    entry = _entries().PluginEntry.from_mapping("演示", {"docs": "只有描述"})

    assert entry.short_desc == ""
    assert entry.icon == ""
    assert entry.links == {}
    assert entry.platforms == []


def test_normalize_entry_emits_new_fields():
    data = _entries().normalize_entry(
        "演示",
        {
            "docs": "描述",
            "requires": "0.30",
            "requires_lkapi": 5,
            "short_desc": "一句话",
            "links": {"homepage": "https://example.com"},
            "platforms": ["qq"],
        },
    )

    assert data["requires"] == "0.30"
    assert data["framework"] == "0.30"
    assert "requires_lkapi" not in data
    assert "lkapi" not in data
    assert data["short_desc"] == "一句话"
    assert data["links"] == {"homepage": "https://example.com"}
    assert data["platforms"] == ["qq"]


@pytest.mark.parametrize("field", ["framework", "requires"])
def test_normalize_entry_repo_plugin_drops_and_ignores_requirement_fields(field):
    data = _entries().normalize_entry(
        "仓库插件",
        {"repo": "https://github.com/x/y", field: "0.30"},
    )

    assert "framework" not in data
    assert "requires" not in data


# ---------------------------------------------------------------- 安装拦截


def _stub_install(monkeypatch, raw: dict):
    ds = _data_source()
    calls: list[str] = []
    monkeypatch.setattr(ds.PluginManager, "plugin_list", {"演示": raw}, raising=False)

    async def fake_install(plugin_name, entry, load):
        calls.append(plugin_name)

    monkeypatch.setattr(ds.PluginManager, "_install_plugin", staticmethod(fake_install))
    return ds, calls


def test_install_blocks_incompatible_without_force(monkeypatch):
    ds, calls = _stub_install(monkeypatch, {"path": "plugins.demo", "requires": "0.30"})

    with pytest.raises(ds.PluginError) as exc:
        asyncio.run(ds.PluginManager.install_plugin("演示", False))

    assert "0.30" in str(exc.value)
    assert "-f" in str(exc.value)
    assert calls == []


def test_install_force_bypasses_compat(monkeypatch):
    ds, calls = _stub_install(monkeypatch, {"path": "plugins.demo", "requires": "0.30"})

    asyncio.run(ds.PluginManager.install_plugin("演示", False, force=True))

    assert calls == ["演示"]


def test_install_allows_plugin_without_requirement(monkeypatch):
    ds, calls = _stub_install(monkeypatch, {"path": "plugins.demo"})

    asyncio.run(ds.PluginManager.install_plugin("演示", False))

    assert calls == ["演示"]


# ---------------------------------------------------------------- 更新拦截


def _stub_update(monkeypatch, raw: dict):
    ds, calls = _stub_install(monkeypatch, raw)

    async def fake_reload(_name):
        return None

    monkeypatch.setattr(
        ds.PluginRuntimeManager, "reload_plugin", staticmethod(fake_reload)
    )
    return ds, calls


def test_update_blocks_incompatible_without_force(monkeypatch):
    ds, calls = _stub_update(monkeypatch, {"path": "plugins.demo", "requires": "0.30"})

    ok, msg = asyncio.run(ds.PluginManager.update_plugin("演示"))

    assert ok is False
    assert "0.30" in msg
    assert "-f" in msg
    assert calls == []


def test_update_force_bypasses_compat(monkeypatch):
    ds, calls = _stub_update(monkeypatch, {"path": "plugins.demo", "requires": "0.30"})

    ok, _ = asyncio.run(ds.PluginManager.update_plugin("演示", force=True))

    assert ok is True
    assert calls == ["演示"]


# ---------------------------------------------------------------- 商店返回


def _store_route():
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    return next(
        route
        for route in store.router.routes
        if getattr(route, "path", "") == "/store/get_plugin_store"
    )


def _offline_store(monkeypatch, plugin_list: dict):
    ds = _data_source()
    normalized = {
        name: _entries().normalize_entry(name, info)
        for name, info in plugin_list.items()
    }

    async def fake_get_plugin_list():
        return normalized

    async def fake_get_entry(plugin_name):
        return ds.PluginEntry.from_mapping(plugin_name, normalized[plugin_name])

    monkeypatch.setattr(
        ds.PluginManager,
        "get_plugin_list",
        classmethod(lambda cls: fake_get_plugin_list()),
    )
    monkeypatch.setattr(ds.PluginManager, "plugin_list", normalized, raising=False)
    monkeypatch.setattr(
        ds.PluginManager,
        "get_entry",
        classmethod(lambda cls, name: fake_get_entry(name)),
    )


def test_store_api_exposes_metadata_and_new_requirement(monkeypatch):
    _offline_store(
        monkeypatch,
        {
            "演示": {
                "path": "plugins.demo",
                "docs": "完整描述",
                "short_desc": "一句话",
                "icon": "icon.png",
                "links": {"homepage": "https://example.com"},
                "platforms": ["qq"],
                "requires": "0.24",
                "requires_lkapi": 2,
            }
        },
    )

    data = asyncio.run(_store_route().endpoint()).model_dump()["data"]
    item = data["plugin_list"][0]

    assert item["short_desc"] == "一句话"
    assert item["icon"] == "icon.png"
    assert item["links"] == {"homepage": "https://example.com"}
    assert item["platforms"] == ["qq"]
    assert item["require_framework"] == "0.24"
    assert "require_lkapi" not in item
    assert "lkapi_note" not in item
    assert item["compatible"] is True
