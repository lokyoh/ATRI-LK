import asyncio
import time

import pytest


def _compat():
    from ATRI.system.plugin_store import compat

    return compat


def _version():
    from ATRI import version

    return version


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


def _service():
    from ATRI import service

    return service


def _state():
    from ATRI.system.plugin_store import state

    return state


def test_framework_version_derives_from_dunder_version():
    assert _version().framework_version() == "0.25"


def test_compat_range_is_single_source_of_truth():
    version = _version()

    assert version.COMPAT_FRAMEWORK == ("0.24", "0.25")
    assert version.compat_range() == "0.24-0.25"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.24", (0, 24)),
        ("0.25", (0, 25)),
        ("1.2.3", (1, 2, 3)),
        ("v0.24", (0, 24)),
        ("", None),
        (None, None),
        ("abc", None),
    ],
)
def test_parse_version(text, expected):
    assert _version().parse_version(text) == expected


def test_compare_versions_pads_short_side():
    version = _version()

    assert version.compare_versions((1, 2), (1, 2, 0)) == 0
    assert version.compare_versions((1, 10), (1, 9)) == 1
    assert version.compare_versions((0, 9), (0, 24)) == -1


@pytest.mark.parametrize(
    ("framework", "expected"),
    [
        ("0.24", True),
        ("0.25", True),
        ("0.24.1", True),
        ("0.23", False),
        ("0.26", False),
        ("", False),
    ],
)
def test_is_supported_uses_configured_range(framework, expected):
    assert _version().is_supported(framework) is expected


@pytest.mark.parametrize("member", ["SYSTEM", "ENTERTAINMENT", "GAME", "HIDDEN"])
def test_normalize_type_accepts_enum_name_value_and_key(member):
    from ATRI.service import Service

    expected = getattr(Service.ServiceType, member).value
    normalize = _compat().normalize_type

    assert normalize(member) == expected
    assert normalize(expected) == expected
    assert normalize(member.lower()) == expected


@pytest.mark.parametrize("raw", ["", None, 0])
def test_normalize_type_treats_blank_as_declared_nothing(raw):
    assert _compat().normalize_type(raw) == ""


def test_normalize_type_keeps_unknown_value():
    assert _compat().normalize_type("将来的种类") == "将来的种类"


def test_known_types_exclude_closed():
    from ATRI.service import Service

    types = _compat().known_types()

    assert Service.ServiceType.CLOSED.value not in types
    assert Service.ServiceType.ENTERTAINMENT.value in types


def test_requirement_from_mapping_reads_declared_fields():
    requirement = _compat().PluginRequirement.from_mapping(
        {"type": "entertainment", "framework": "0.24"}
    )

    assert requirement.type == "娱乐服务"
    assert requirement.framework == "0.24"
    assert requirement.declared is True


@pytest.mark.parametrize(
    "data",
    [
        {"lkapi": 2},
        {"lkapi": "2"},
        {"requires_lkapi": 99},
        {"requires_lkapi": "unexpected"},
    ],
)
def test_requirement_ignores_deprecated_lkapi_fields(data):
    requirement = _compat().PluginRequirement.from_mapping(data)

    assert requirement.type == ""
    assert requirement.framework == ""
    assert requirement.declared is False


def test_requirement_accepts_plugin_type_alias():
    requirement = _compat().PluginRequirement.from_mapping({"plugin_type": "游戏服务"})

    assert requirement.type == "游戏服务"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.24", "0.24"),
        ("v0.25", "0.25"),
        ("0.24.1", "0.24.1"),
        (0.24, "0.24"),
        (">=0.24", ""),
        ("<0.25", ""),
        ("0.23, <0.25", ""),
        ("^0.24", ""),
        ("", ""),
        (None, ""),
        (True, ""),
        ("abc", ""),
    ],
)
def test_requirement_framework_accepts_single_version_only(raw, expected):
    requirement = _compat().PluginRequirement.from_mapping({"framework": raw})

    assert requirement.framework == expected


def test_requirement_declared_is_false_for_empty_mapping():
    requirement = _compat().PluginRequirement.from_mapping({})

    assert requirement.declared is False
    assert _compat().check(requirement).ok is True


def test_check_passes_when_framework_inside_range():
    requirement = _compat().PluginRequirement.from_mapping({"framework": "0.24"})

    result = _compat().check(requirement)

    assert result.ok is True
    assert result.reason == ""
    assert result.supported == "0.24-0.25"


def test_check_flags_framework_outside_range():
    requirement = _compat().PluginRequirement.from_mapping({"framework": "0.26"})

    result = _compat().check(requirement)

    assert result.ok is False
    assert "0.26" in result.reason
    assert "0.24-0.25" in result.reason


def test_check_ignores_deprecated_lkapi_fields():
    requirement = _compat().PluginRequirement.from_mapping(
        {"framework": "0.30", "lkapi": 99, "requires_lkapi": 1}
    )

    result = _compat().check(requirement)

    assert result.ok is False
    assert "0.30" in result.reason
    assert "lkapi" not in result.reason
    assert not hasattr(result, "lkapi")


def test_normalize_entry_keeps_legacy_fields():
    entry = _entries().normalize_entry(
        "老插件",
        {"path": "plugins.legacy", "docs": "d", "version": "1.0.0", "author": "a"},
    )

    assert entry["path"] == "plugins.legacy"
    assert entry["is_dir"] is True
    assert entry["type"] == ""
    assert entry["framework"] == ""
    assert "lkapi" not in entry
    assert "requires_lkapi" not in entry


def test_normalize_entry_drops_deprecated_lkapi_fields():
    entry = _entries().normalize_entry(
        "老插件",
        {"framework": "0.24", "lkapi": 2, "requires_lkapi": 2},
    )

    assert entry["framework"] == "0.24"
    assert "lkapi" not in entry
    assert "requires_lkapi" not in entry


def test_normalize_entry_canonicalizes_framework():
    entry = _entries().normalize_entry("x", {"framework": "v0.25"})

    assert entry["framework"] == "0.25"


@pytest.mark.parametrize(
    ("framework", "expected"),
    [
        ("0.22", "outdated"),
        ("0.23", "outdated"),
        ("0.24", "supported"),
        ("0.25", "supported"),
        ("0.26", "newer"),
        ("", "unknown"),
        ("abc", "unknown"),
    ],
)
def test_framework_status_distinguishes_old_from_new(framework, expected):
    assert _version().framework_status(framework) == expected


@pytest.mark.parametrize(
    ("data", "status", "label"),
    [
        ({}, "unknown", "未知兼容性"),
        ({"type": "娱乐服务"}, "unknown", "未知兼容性"),
        ({"lkapi": 2}, "unknown", "未知兼容性"),
        ({"framework": "0.23"}, "outdated", "版本过时，可能不兼容"),
        ({"framework": "0.22"}, "outdated", "版本过时，可能不兼容"),
        ({"framework": "0.24"}, "supported", "兼容"),
        ({"framework": "0.25"}, "supported", "兼容"),
        ({"framework": "0.26"}, "newer", "版本过新，可能不兼容"),
    ],
)
def test_compat_label_matches_requested_wording(data, status, label):
    result = _compat().check(_compat().PluginRequirement.from_mapping(data))

    assert result.status == status
    assert result.label == label


def test_unknown_status_is_not_reported_as_failure():
    """未写框架版本只是「未知」，不该带出不兼容原因。"""
    result = _compat().check(_compat().PluginRequirement.from_mapping({}))

    assert result.label == "未知兼容性"
    assert result.reason == ""


def test_outdated_reports_both_version_and_range():
    result = _compat().check(
        _compat().PluginRequirement.from_mapping({"framework": "0.23"})
    )

    assert result.status == "outdated"
    assert "0.23" in result.reason
    assert "0.24-0.25" in result.reason


def test_plugin_entry_repo_decides_install_path():
    """仓库型看 repo，不看 version；version=github 只是展示用的占位。"""
    entry_cls = _data_source().PluginEntry

    with_repo = entry_cls.from_mapping("a", {"repo": "https://github.com/x/y"})
    assert with_repo.repo and with_repo.target_path.parts[0] == "plugins"

    plain = entry_cls.from_mapping("c", {"path": "plugins.c"})
    assert not plain.repo


def test_plugin_entry_target_path_for_github_uses_repo_name():
    entry = _data_source().PluginEntry.from_mapping(
        "HelloWorld", {"repo": "https://github.com/lokyoh/atrilk_plugin_helloworld"}
    )

    assert entry.target_path.name == "atrilk_plugin_helloworld"


def test_plugin_entry_target_path_handles_dot_path():
    entry = _data_source().PluginEntry.from_mapping(
        "卡片", {"path": "plugins.card_analysis"}
    )

    assert entry.target_path.parts == ("plugins", "card_analysis")


def test_plugin_entry_inherits_fallback_type_and_author():
    entry = _data_source().PluginEntry.from_mapping(
        "HelloWorld",
        {"repo": "https://github.com/x/y"},
        fallback_type="其他服务",
        fallback_author="l_o_o_k",
    )

    assert entry.requirement.type == "其他服务"
    assert entry.author == "l_o_o_k"


@pytest.mark.parametrize("field", ["framework", "requires"])
def test_repo_entry_ignores_index_requirement_fields(field):
    entry = _data_source().PluginEntry.from_mapping(
        "仓库插件",
        {"repo": "https://github.com/x/y", field: "0.24"},
    )

    assert entry.requirement.framework == ""


@pytest.mark.parametrize("field", ["framework", "requires"])
def test_get_entry_repo_ignores_stale_index_requirement(monkeypatch, field):
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {
            "仓库插件": {
                "repo": "https://github.com/x/y",
                "version": "github",
                field: "0.20",
            }
        },
    )
    monkeypatch.setattr(_state(), "_meta_cache", {})
    monkeypatch.setattr(_state(), "_meta_failures", {})
    monkeypatch.setattr(
        data_source.PluginManager, "read_local_meta", staticmethod(lambda *a: {})
    )

    async def boom(repo):
        raise data_source.PluginError("网络不通")

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(boom)
    )

    entry = asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert entry.requirement.framework == ""


@pytest.mark.parametrize("field", ["framework", "requires"])
def test_get_entry_repo_index_requirement_does_not_leak_via_meta_merge(
    monkeypatch, field
):
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {
            "仓库插件": {
                "repo": "https://github.com/x/y",
                "version": "github",
                field: "0.20",
            }
        },
    )
    monkeypatch.setattr(_state(), "_meta_cache", {})
    monkeypatch.setattr(_state(), "_meta_failures", {})

    async def fake_meta(repo):
        return {"version": "2.0.0"}

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(fake_meta)
    )

    entry = asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert entry.version == "2.0.0"
    assert entry.requirement.framework == ""


def test_get_entry_merges_remote_meta(monkeypatch):
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {
            "HelloWorld": {
                "repo": "https://github.com/lokyoh/atrilk_plugin_helloworld",
                "version": "github",
                "author": "l_o_o_k",
                "type": "其他服务",
            }
        },
    )

    async def fake_meta(repo):
        return {
            "name": "HelloWorld",
            "version": "1.0.0",
            "type": "娱乐服务",
            "framework": "0.25",
        }

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(fake_meta)
    )

    entry = asyncio.run(data_source.PluginManager.get_entry("HelloWorld"))

    assert entry.version == "1.0.0"
    assert entry.requirement.type == "娱乐服务"
    assert entry.requirement.framework == "0.25"


def test_get_entry_falls_back_when_meta_unavailable(monkeypatch):
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"HelloWorld": {"repo": "https://github.com/x/y", "version": "github"}},
    )

    async def boom(repo):
        raise data_source.PluginError("网络不通")

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(boom)
    )

    entry = asyncio.run(data_source.PluginManager.get_entry("HelloWorld"))

    assert entry.repo == "https://github.com/x/y"
    assert entry.version == "github"


def test_get_entry_rejects_unknown_plugin(monkeypatch):
    data_source = _data_source()
    monkeypatch.setattr(data_source.PluginManager, "plugin_list", {})

    with pytest.raises(data_source.PluginError):
        asyncio.run(data_source.PluginManager.get_entry("不存在"))


def _store_route():
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    return next(
        route
        for route in store.router.routes
        if getattr(route, "path", "") == "/store/get_plugin_store"
    )


def _offline_store(monkeypatch, plugin_list: dict):
    data_source = _data_source()
    normalized = {
        name: _entries().normalize_entry(name, info)
        for name, info in plugin_list.items()
    }

    async def fake_get_plugin_list():
        return normalized

    async def fake_check_update(plugin_name):
        return None

    async def fake_get_entry(plugin_name):
        return data_source.PluginEntry.from_mapping(
            plugin_name, normalized[plugin_name]
        )

    monkeypatch.setattr(
        data_source.PluginManager,
        "get_plugin_list",
        classmethod(lambda cls: fake_get_plugin_list()),
    )
    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", normalized, raising=False
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "get_entry",
        classmethod(lambda cls, n: fake_get_entry(n)),
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "check_update",
        classmethod(lambda cls, n: fake_check_update(n)),
    )
    return data_source


def test_store_api_exposes_requirement_fields(monkeypatch):
    _offline_store(
        monkeypatch,
        {
            "棋类游戏": {
                "path": "plugins.boardgame",
                "docs": "棋类游戏",
                "version": "0.1.1",
                "author": "xipesoy",
                "is_dir": True,
                "type": "游戏服务",
                "framework": "0.24",
                "lkapi": 2,
            },
            "未来的插件": {
                "path": "plugins.future",
                "docs": "需要更高版本",
                "version": "9.9.9",
                "author": "someone",
                "is_dir": True,
                "type": "功能性服务",
                "framework": "0.30",
                "lkapi": 99,
            },
        },
    )

    data = asyncio.run(_store_route().endpoint()).model_dump()["data"]
    by_name = {item["name"]: item for item in data["plugin_list"]}

    assert data["framework_version"] == "0.25"
    assert data["supported_framework"] == "0.24-0.25"
    assert "lkapi_version" not in data

    ok_item = by_name["棋类游戏"]
    assert ok_item["plugin_type"] == "游戏服务"
    assert ok_item["require_framework"] == "0.24"
    assert "require_lkapi" not in ok_item
    assert "lkapi_note" not in ok_item
    assert ok_item["compatible"] is True
    assert ok_item["compat_status"] == "supported"
    assert ok_item["compat_label"] == "兼容"
    assert ok_item["compat_reason"] == ""

    bad_item = by_name["未来的插件"]
    assert bad_item["compatible"] is False
    assert "0.30" in bad_item["compat_reason"]
    assert "lkapi" not in bad_item["compat_reason"]


def test_store_api_without_declarations_reports_unknown(monkeypatch):
    """没写框架版本：不判失败，但要标成「未知兼容性」。"""
    _offline_store(
        monkeypatch,
        {
            "老插件": {
                "path": "plugins.legacy",
                "docs": "d",
                "version": "1.0.0",
                "author": "a",
                "is_dir": True,
            }
        },
    )

    data = asyncio.run(_store_route().endpoint()).model_dump()["data"]
    item = data["plugin_list"][0]

    assert item["plugin_type"] == ""
    assert item["require_framework"] == ""
    assert "require_lkapi" not in item
    assert "lkapi_note" not in item
    assert item["compatible"] is True
    assert item["compat_status"] == "unknown"
    assert item["compat_label"] == "未知兼容性"


def test_store_api_marks_outdated_framework(monkeypatch):
    """低于兼容区间的框架版本要标成「版本过时，可能不兼容」。"""
    _offline_store(
        monkeypatch,
        {
            "陈旧插件": {
                "path": "plugins.old",
                "docs": "d",
                "version": "1.0.0",
                "author": "a",
                "is_dir": True,
                "framework": "0.23",
            }
        },
    )

    data = asyncio.run(_store_route().endpoint()).model_dump()["data"]
    item = data["plugin_list"][0]

    assert item["compatible"] is False
    assert item["compat_status"] == "outdated"
    assert item["compat_label"] == "版本过时，可能不兼容"
    assert "0.23" in item["compat_reason"]
    assert "0.24-0.25" in item["compat_reason"]


def test_store_list_reads_remote_meta_for_git_plugins(monkeypatch):
    """列表里的适配版本以仓库远端 meta.yml 为准，索引只是兜底。

    回归的问题：列表曾只读索引。开发者改了仓库里的 meta.yml（例如把
    framework 提到新版本），索引没更新，列表就还按旧要求判兼容性——
    拿旧版本的声明去衡量新版本的代码。
    """
    data_source = _data_source()
    calls = []

    async def fake_meta(repo):
        calls.append(repo)
        return {"framework": "0.30", "lkapi": 9, "version": "2.0.0"}

    normalized = {
        "仓库插件": _entries().normalize_entry(
            "仓库插件",
            {
                "repo": "https://github.com/x/y",
                "version": "github",
                "docs": "d",
                "author": "a",
                "type": "功能性服务",
            },
        )
    }

    async def fake_get_plugin_list():
        return normalized

    async def fake_check_update(plugin_name):
        return None

    monkeypatch.setattr(
        data_source.PluginManager,
        "get_plugin_list",
        classmethod(lambda cls: fake_get_plugin_list()),
    )
    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", normalized, raising=False
    )
    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(fake_meta)
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "check_update",
        classmethod(lambda cls, n: fake_check_update(n)),
    )
    monkeypatch.setattr(_state(), "_meta_cache", {})

    data = asyncio.run(_store_route().endpoint()).model_dump()["data"]
    item = data["plugin_list"][0]

    assert calls == ["https://github.com/x/y"], "仓库型插件要读远端 meta.yml"
    assert item["name"] == "仓库插件"
    assert item["plugin_type"] == "功能性服务"
    assert item["github_url"] == "https://github.com/x/y"
    # 适配版本来自远端，不是索引
    assert item["require_framework"] == "0.30"
    assert item["version"] == "2.0.0"
    assert item["compatible"] is False
    assert item["compat_status"] == "newer"


# ------------------------------------------- 适配版本以远端 meta.yml 为准


def _git_plugin_list(data_source, extra: dict | None = None) -> dict:
    info = {
        "repo": "https://github.com/x/y",
        "version": "github",
        "docs": "d",
        "author": "a",
        "type": "功能性服务",
    }
    info.update(extra or {})
    return {"仓库插件": _entries().normalize_entry("仓库插件", info)}


def test_get_entry_prefers_remote_version_over_index(monkeypatch):
    """索引里的 framework 落后时，要以仓库当前声明的为准。"""
    data_source = _data_source()
    plugin_list = _git_plugin_list(data_source, {"framework": "0.20", "lkapi": 1})
    monkeypatch.setattr(data_source.PluginManager, "plugin_list", plugin_list)
    monkeypatch.setattr(_state(), "_meta_cache", {})

    async def fake_meta(repo):
        return {"framework": "0.25", "lkapi": 2}

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(fake_meta)
    )

    entry = asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert entry.requirement.framework == "0.25"
    # 远端没写的字段仍沿用索引
    assert entry.requirement.type == "功能性服务"


def test_get_entry_falls_back_to_local_meta_when_remote_fails(monkeypatch, tmp_path):
    """远端拿不到时退回本地 meta.yml，别直接回到索引。"""
    data_source = _data_source()
    plugin_dir = tmp_path / "y"  # repo 名决定落点
    plugin_dir.mkdir()
    (plugin_dir / "meta.yml").write_text(
        "framework: 0.24\nlkapi: 3\n", encoding="utf-8"
    )

    plugin_list = _git_plugin_list(data_source, {"framework": "0.20"})
    monkeypatch.setattr(data_source.PluginManager, "plugin_list", plugin_list)
    monkeypatch.setattr(_state(), "_meta_cache", {})
    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path)

    async def boom(repo):
        raise data_source.PluginError("网络不通")

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(boom)
    )

    entry = asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert entry.requirement.framework == "0.24"
    assert not hasattr(entry.requirement, "lkapi")


def test_remote_meta_is_cached(monkeypatch):
    """同一仓库在 TTL 内只请求一次。"""
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", _git_plugin_list(data_source)
    )
    monkeypatch.setattr(_state(), "_meta_cache", {})
    calls = []

    async def fake_meta(repo):
        calls.append(repo)
        return {"framework": "0.24"}

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(fake_meta)
    )

    asyncio.run(data_source.PluginManager.get_entry("仓库插件"))
    asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert calls == ["https://github.com/x/y"]


def test_meta_failure_enters_short_cooldown(monkeypatch):
    """失败进短冷却，不当场重试，但也不进正缓存。

    断网时每开一次页面把 N 个仓库重试一遍很浪费；可失败永久缓存又会让
    网络恢复后再也拉不到。冷却期正好卡在两者之间。
    """
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", _git_plugin_list(data_source)
    )
    monkeypatch.setattr(
        data_source.PluginManager, "read_local_meta", staticmethod(lambda *a: {})
    )
    calls = []

    async def boom(repo):
        calls.append(repo)
        raise data_source.PluginError("网络不通")

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(boom)
    )

    asyncio.run(data_source.PluginManager.get_entry("仓库插件"))
    asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert len(calls) == 1, "冷却期内不该重复请求"
    assert "https://github.com/x/y" not in _state()._meta_cache, "失败不进正缓存"


def test_meta_retries_after_cooldown(monkeypatch):
    """冷却过期后要能重新拉，否则网络恢复也永远拿不到。"""
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", _git_plugin_list(data_source)
    )
    monkeypatch.setattr(
        data_source.PluginManager, "read_local_meta", staticmethod(lambda *a: {})
    )
    calls = []

    async def boom(repo):
        calls.append(repo)
        raise data_source.PluginError("网络不通")

    monkeypatch.setattr(
        data_source.PluginManager, "get_github_plugin_meta", staticmethod(boom)
    )
    monkeypatch.setattr(_state(), "META_FAILURE_COOLDOWN", 0)

    asyncio.run(data_source.PluginManager.get_entry("仓库插件"))
    asyncio.run(data_source.PluginManager.get_entry("仓库插件"))

    assert len(calls) == 2


def test_meta_cache_expires(monkeypatch):
    monkeypatch.setattr(_state(), "META_CACHE_TTL", 0)
    monkeypatch.setattr(
        _state(),
        "_meta_cache",
        {"https://github.com/x/y": (0.0, {"framework": "0.24"})},
    )

    assert _state().meta_cached("https://github.com/x/y") is None


def test_get_github_plugin_meta_tries_master(monkeypatch):
    """仓库默认分支是 master 时也要能取到。"""
    data_source = _data_source()
    seen = []

    class _Resp:
        def __init__(self, status):
            self.status_code = status
            self.text = "framework: 0.24\n"

    async def fake_get(url, **kwargs):
        seen.append(url)
        return _Resp(404 if "/main/" in url else 200)

    monkeypatch.setattr(data_source.request, "get", fake_get)

    meta = asyncio.run(
        data_source.PluginManager.get_github_plugin_meta("https://github.com/x/y")
    )

    assert str(meta["framework"]) == "0.24"
    assert any("/main/" in u for u in seen)
    assert any("/master/" in u for u in seen)


def test_get_entries_is_concurrent(monkeypatch):
    """批量取要并发，不能一条条排队。"""
    import time as _time

    data_source = _data_source()

    async def slow_entry(name):
        await asyncio.sleep(0.05)
        return data_source.PluginEntry.from_mapping(name, {})

    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", {f"p{i}": {} for i in range(10)}
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "get_entry",
        classmethod(lambda cls, n: slow_entry(n)),
    )

    started = _time.perf_counter()
    entries = asyncio.run(data_source.PluginManager.get_entries())
    elapsed = _time.perf_counter() - started

    assert len(entries) == 10
    assert elapsed < 0.3, f"10 条串行会超过 0.5s，实际 {elapsed:.2f}s"


# --------------------------------------------------- 插件模板必须能过兼容检查


# --------------------------------- 列表页不联网查更新，检查更新走独立接口


def test_store_list_does_not_call_check_update(monkeypatch):
    """列表接口不能逐条联网查更新：串行 N 次远端请求会把页面拖到超时。"""
    data_source = _data_source()
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    normalized = {
        "仓库插件": _entries().normalize_entry(
            "仓库插件",
            {
                "repo": "https://github.com/x/y",
                "version": "github",
                "docs": "d",
                "author": "a",
                "type": "功能性服务",
            },
        )
    }
    calls = []

    async def boom(_name):
        calls.append(_name)
        raise AssertionError("列表接口不该联网查更新")

    monkeypatch.setattr(
        data_source.PluginManager,
        "get_plugin_list",
        classmethod(lambda cls: _prep(normalized)),
    )
    monkeypatch.setattr(
        data_source.PluginManager, "plugin_list", normalized, raising=False
    )
    monkeypatch.setattr(
        data_source.PluginManager, "check_update", classmethod(lambda cls, n: boom(n))
    )
    monkeypatch.setattr(
        data_source.PluginManager,
        "get_github_plugin_meta",
        staticmethod(lambda repo: _empty_meta()),
    )
    monkeypatch.setattr(_state(), "_meta_cache", {})
    monkeypatch.setattr(_state(), "_update_cache", {})

    route = next(
        r
        for r in store.router.routes
        if getattr(r, "path", "") == "/store/get_plugin_store"
    )
    data = asyncio.run(route.endpoint()).model_dump()["data"]

    assert calls == [], "列表接口不应调用 check_update"
    item = data["plugin_list"][0]
    # 没有缓存结果时是「未知」，不是「需更新」
    assert item["need_update"] is False
    assert item["local_version"] is None


async def _prep(value):
    return value


async def _empty_meta():
    return {}


def test_cached_update_state_expires(monkeypatch):
    data_source = _data_source()
    monkeypatch.setattr(_state(), "UPDATE_CACHE_TTL", 0)
    monkeypatch.setattr(_state(), "_update_cache", {"演示": (0.0, ("1.0", "1.1"))})

    assert data_source.PluginManager.cached_update_state("演示") is None


def test_cached_update_state_returns_recent(monkeypatch):
    data_source = _data_source()
    monkeypatch.setattr(_state(), "_update_cache", {})
    _state().remember_update_state("演示", ("1.0", "1.1"))

    assert data_source.PluginManager.cached_update_state("演示") == ("1.0", "1.1")


def test_check_updates_skips_uninstalled(monkeypatch):
    """没装的插件没有「有没有更新」这回事，不该出现在结果里。"""
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"a": {"path": "plugins.a"}},
        raising=False,
    )
    monkeypatch.setattr(_service().ServiceTools, "service_list", {}, raising=False)

    result = asyncio.run(data_source.PluginManager.check_updates())

    assert result == {}


def test_check_updates_respects_budget(monkeypatch):
    """单个插件卡住时，整体在预算内返回，卡住的按未知。"""
    data_source = _data_source()
    monkeypatch.setattr(
        data_source.PluginManager,
        "plugin_list",
        {"快": {"path": "plugins.fast"}, "慢": {"path": "plugins.slow"}},
        raising=False,
    )
    monkeypatch.setattr(
        _service().ServiceTools,
        "service_list",
        {"快": object(), "慢": object()},
        raising=False,
    )
    monkeypatch.setattr(_state(), "UPDATE_CHECK_BUDGET", 0.2)
    monkeypatch.setattr(_state(), "_update_cache", {})

    async def fake_uncached(_cls, name):
        if name == "慢":
            await asyncio.sleep(5)
        return ("1.0", "1.1") if name == "快" else None

    monkeypatch.setattr(
        data_source.PluginManager,
        "_check_update_uncached",
        classmethod(fake_uncached),
    )

    started = time.perf_counter()
    result = asyncio.run(data_source.PluginManager.check_updates())
    elapsed = time.perf_counter() - started

    assert elapsed < 1.5, f"应在预算内返回，实际 {elapsed:.2f}s"
    assert result["快"] == ("1.0", "1.1")
    assert result["慢"] is None


def test_new_store_check_updates_route_exists():
    """WebUI 的「检查更新」按钮要有个能调的接口。"""
    from ATRI.system.webapi.api.tabs.plugin_manage import store

    paths = {getattr(r, "path", "") for r in store.router.routes}

    assert "/store/check_updates" in paths


def test_target_path_matches_single_file_install_target():
    """单文件型插件的 target_path 必须等于实际落点。

    回归：``plugins.coser`` 的 target_path 曾返回 ``plugins/coser``（无 .py），
    而安装实际写到 ``plugins/coser.py``。备份、回滚、清理都会作用在错误位置。
    """
    entry = _data_source().PluginEntry.from_mapping(
        "coser", {"path": "plugins.coser", "is_dir": False}
    )

    assert entry.target_path.parts == ("plugins", "coser.py")


def test_target_path_keeps_directory_for_dir_plugin():
    entry = _data_source().PluginEntry.from_mapping(
        "棋类游戏", {"path": "plugins.boardgame", "is_dir": True}
    )

    assert entry.target_path.parts == ("plugins", "boardgame")
