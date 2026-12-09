"""插件商店第 8/9/10/11 项的回归。

8. 索引只在手动刷新时联网，日常读取不重复拉 GitHub；并发拉取合并成一次
9. 仓库型插件更新失败时回滚到更新前的 commit
10. 安装前静态校验插件包（入口文件、可编译、meta.yml）
11. 依赖安装固定用当前解释器 ``sys.executable -m pip``
"""

import asyncio
import sys
from pathlib import Path

import pytest


def _data_source():
    from ATRI.system.plugin_store import data_source

    return data_source


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


def _installer():
    from ATRI.system.plugin_store import installer

    return installer


def _deps():
    from ATRI.system.plugin_store import deps

    return deps


def _load():
    from ATRI import load

    return load


def _state():
    from ATRI.system.plugin_store import state

    return state


def _verify():
    from ATRI.system.plugin_store import verify

    return verify


# --------------------------------------------------- 11. pip 固定当前解释器


def test_pip_command_uses_current_interpreter(tmp_path):
    cmd = _deps().pip_install_args(tmp_path / "requirements.txt")

    assert sys.executable in cmd
    assert "-m" in cmd and "pip" in cmd
    # 不能再是裸 pip（会落到 PATH 上的其它解释器）
    assert cmd[0] != "pip"


def test_pip_command_handles_spaces_in_path(tmp_path):
    """路径含空格时命令必须能正确解析（Windows 常见）。"""
    target = tmp_path / "有 空格" / "requirements.txt"
    cmd = _deps().pip_install_args(target)

    # 参数以列表直传，含空格的路径无需额外引号
    assert str(target) in cmd


# ------------------------------------------------------------ 8. 索引缓存


def test_ensure_list_does_not_refetch_when_cached(monkeypatch):
    ds = _data_source()
    calls = []

    async def fake_fetch(cls):
        calls.append(1)
        cls.plugin_list = {"演示": {"path": "plugins.demo"}}

    monkeypatch.setattr(ds.PluginManager, "fresh_list", classmethod(fake_fetch))
    monkeypatch.setattr(ds.PluginManager, "plugin_list", {}, raising=False)

    asyncio.run(ds.PluginManager.ensure_list())
    asyncio.run(ds.PluginManager.ensure_list())
    asyncio.run(ds.PluginManager.ensure_list())

    assert len(calls) == 1, "已有数据时不应重复联网"


def test_refresh_list_always_refetches(monkeypatch):
    ds = _data_source()
    calls = []

    async def fake_fetch(cls):
        calls.append(1)
        cls.plugin_list = {"演示": {"path": "plugins.demo"}}

    monkeypatch.setattr(ds.PluginManager, "fresh_list", classmethod(fake_fetch))
    monkeypatch.setattr(ds.PluginManager, "plugin_list", {"旧": {}}, raising=False)

    asyncio.run(ds.PluginManager.refresh_list())
    asyncio.run(ds.PluginManager.refresh_list())

    assert len(calls) == 2, "手动刷新必须每次都联网"


def test_failed_fetch_keeps_previous_list(monkeypatch):
    """网络失败不能把已有列表清空。"""
    ds = _data_source()
    existing = {"已有": {"path": "plugins.old"}}
    monkeypatch.setattr(ds.PluginManager, "plugin_list", dict(existing), raising=False)

    async def boom(cls):
        raise ds.PluginError("网络不通")

    monkeypatch.setattr(ds.PluginManager, "fresh_list", classmethod(boom))

    result = asyncio.run(ds.PluginManager.ensure_list())

    assert result == existing


def test_concurrent_ensure_list_fetches_once(monkeypatch):
    """并发进入时只拉一次索引。"""
    ds = _data_source()
    calls = []

    async def fake_fetch(cls):
        calls.append(1)
        await asyncio.sleep(0.05)
        cls.plugin_list = {"演示": {"path": "plugins.demo"}}

    monkeypatch.setattr(ds.PluginManager, "fresh_list", classmethod(fake_fetch))
    monkeypatch.setattr(ds.PluginManager, "plugin_list", {}, raising=False)

    async def main():
        await asyncio.gather(*(ds.PluginManager.ensure_list() for _ in range(5)))

    asyncio.run(main())

    assert len(calls) == 1


# ------------------------------------------------------- 10. 安装前校验


def test_validate_accepts_well_formed_dir(tmp_path):
    plugin = tmp_path / "demo"
    plugin.mkdir()
    (plugin / "__init__.py").write_text("print('hi')\n", encoding="utf-8")

    assert _verify().validate_plugin_files(plugin, True) == []


def test_validate_rejects_missing_init(tmp_path):
    plugin = tmp_path / "demo"
    plugin.mkdir()

    problems = _verify().validate_plugin_files(plugin, True)

    assert any("__init__.py" in p for p in problems)


def test_validate_rejects_syntax_error(tmp_path):
    plugin = tmp_path / "demo"
    plugin.mkdir()
    (plugin / "__init__.py").write_text("def broken(:\n", encoding="utf-8")

    problems = _verify().validate_plugin_files(plugin, True)

    assert any("语法错误" in p for p in problems)


def test_validate_rejects_missing_single_file(tmp_path):
    problems = _verify().validate_plugin_files(tmp_path / "nope.py", False)

    assert problems and "不存在" in problems[0]


def test_validate_accepts_single_file(tmp_path):
    target = tmp_path / "single.py"
    target.write_text("x = 1\n", encoding="utf-8")

    assert _verify().validate_plugin_files(target, False) == []


def test_validate_rejects_bad_meta_yml(tmp_path):
    plugin = tmp_path / "demo"
    plugin.mkdir()
    (plugin / "__init__.py").write_text("x = 1\n", encoding="utf-8")
    (plugin / "meta.yml").write_text("version: [unclosed\n", encoding="utf-8")

    problems = _verify().validate_plugin_files(plugin, True)

    assert any("meta.yml" in p for p in problems)


def test_validate_rejects_meta_without_version(tmp_path):
    plugin = tmp_path / "demo"
    plugin.mkdir()
    (plugin / "__init__.py").write_text("x = 1\n", encoding="utf-8")
    (plugin / "meta.yml").write_text("name: demo\n", encoding="utf-8")

    problems = _verify().validate_plugin_files(plugin, True)

    assert any("version" in p for p in problems)


def test_validate_does_not_execute_plugin_code(tmp_path):
    """静态检查绝不能执行插件代码。"""
    plugin = tmp_path / "demo"
    plugin.mkdir()
    marker = tmp_path / "executed"
    (plugin / "__init__.py").write_text(
        f"open(r'{marker}', 'w').close()\n", encoding="utf-8"
    )

    _verify().validate_plugin_files(plugin, True)

    assert not marker.exists(), "校验过程执行了插件代码"


# --------------------------------------------------------- 9. 更新回滚


def _patch_git(monkeypatch, ds, *, pull_ok=True, head="abc1234def"):
    """把共享 git 模块换成可观测的假实现，返回调用记录。"""
    from ATRI.utils import git

    calls = []

    async def fake_run_git(*args, cwd=None):
        calls.append(args)
        name = args[0]
        if name == "rev-parse":
            return git.GitResult(ok=True, stdout=f"{head}\n", stderr="")
        if name == "pull":
            if not pull_ok:
                return git.GitResult(ok=False, stdout="", stderr="boom")
            return git.GitResult(ok=True, stdout="Updated 1 file", stderr="")
        if name == "reset":
            return git.GitResult(ok=True, stdout="", stderr="")
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake_run_git)
    return calls


def test_update_rolls_back_on_failure(monkeypatch, tmp_path):
    ds = _data_source()
    repo_dir = tmp_path / "plugins" / "demo"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".git").mkdir()

    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path / "plugins")
    calls = _patch_git(monkeypatch, ds, pull_ok=False)

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.update_github_plugin("https://github.com/u/demo"))

    resets = [c for c in calls if c[0] == "reset"]
    assert resets, "失败后应执行 reset --hard 回滚"
    assert any("abc1234def" in c for c in resets), "应回到更新前的 commit"


def test_update_without_previous_commit_skips_rollback(monkeypatch, tmp_path):
    """取不到 commit 时不做 reset（避免 reset 到空引用）。"""
    ds = _data_source()
    repo_dir = tmp_path / "plugins" / "demo"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".git").mkdir()

    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path / "plugins")
    calls = _patch_git(monkeypatch, ds, pull_ok=False, head="")

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.update_github_plugin("https://github.com/u/demo"))

    assert not [c for c in calls if c[0] == "reset"], "没有 commit 时不该 reset"


def test_update_success_does_not_rollback(monkeypatch, tmp_path):
    ds = _data_source()
    repo_dir = tmp_path / "plugins" / "demo"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".git").mkdir()

    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path / "plugins")
    calls = _patch_git(monkeypatch, ds, pull_ok=True)

    asyncio.run(ds.PluginManager.update_github_plugin("https://github.com/u/demo"))

    assert not [c for c in calls if c[0] == "reset"], "成功时不该回滚"


def test_install_rejects_invalid_plugin(monkeypatch, tmp_path):
    """安装流程必须真的调用校验：坏插件不能进到「加载」这一步。"""
    ds = _data_source()
    loaded = []

    async def fake_collect(_cls, _target, _is_dir):
        return [{"path": "plugins/demo/__init__.py", "download_url": "https://x/i"}]

    async def fake_download(file_list, _root=None):
        return None

    async def fake_run(command, cwd=None):
        raise AssertionError("校验未通过时不该继续到 pip/python")

    bad = tmp_path / "plugins" / "demo"
    bad.mkdir(parents=True)
    (bad / "__init__.py").write_text("def broken(:\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path / "plugins")
    monkeypatch.setattr(
        ds.PluginManager, "_collect_download_files", classmethod(fake_collect)
    )
    monkeypatch.setattr(
        ds.PluginManager, "download_github_file", staticmethod(fake_download)
    )
    monkeypatch.setattr(_deps(), "run_command", fake_run)
    monkeypatch.setattr(
        _installer(),
        "nonebot",
        type("NB", (), {"load_plugin": staticmethod(lambda p: loaded.append(p))})(),
    )

    entry = ds.PluginEntry.from_mapping(
        "演示", {"path": "plugins.demo", "is_dir": True, "version": "1.0.0"}
    )

    with pytest.raises(ds.PluginError) as exc:
        asyncio.run(ds.PluginManager._install_plugin("演示", entry, True))

    assert "校验未通过" in str(exc.value)
    assert loaded == [], "校验失败不应加载插件"


# ------------------------------------------ 12. 下载落点不能越出 plugins/


def test_download_target_accepts_normal_path(tmp_path, monkeypatch):
    ds = _data_source()
    monkeypatch.chdir(tmp_path)

    target = ds.PluginManager._download_target("plugins/demo/__init__.py")

    assert target == (tmp_path / "plugins" / "demo" / "__init__.py").resolve()


@pytest.mark.parametrize(
    "raw",
    [
        "../../config.yml",
        "plugins/../../../.env",
        "/etc/passwd",
        "C:/Windows/win.ini",
    ],
)
def test_download_target_rejects_escape(raw, tmp_path, monkeypatch):
    """path 来自远端响应，不能拼到 plugins/ 之外。"""
    ds = _data_source()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ds.PluginError):
        ds.PluginManager._download_target(raw)


def test_download_github_file_writes_nothing_on_escape(monkeypatch, tmp_path):
    """拒绝发生在落盘之前，磁盘不该有任何变化。"""
    ds = _data_source()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yml").write_text("original", encoding="utf-8")

    async def fake_get(url, **kwargs):
        raise AssertionError("越界路径不该发起请求")

    monkeypatch.setattr(ds.request, "get", fake_get)

    with pytest.raises(ds.PluginError):
        asyncio.run(
            ds.PluginManager.download_github_file(
                [{"path": "../../config.yml", "download_url": "https://x/y"}]
            )
        )

    assert (tmp_path / "config.yml").read_text(encoding="utf-8") == "original"


# ---------------------------- 13. 目录型插件现在支持多层子目录


def test_collect_download_files_includes_subdirectories(monkeypatch):
    """trees API 一次列全，子目录里的文件也要收进来。

    改前用 contents API，只列一层，插件带子目录就装不上。
    """
    ds = _data_source()

    async def fake_tree(_cls):
        return {
            "plugins/demo/__init__.py": "sha1",
            "plugins/demo/sub/mod.py": "sha2",
            "plugins/demo/sub/deep/x.py": "sha3",
            "plugins/other/__init__.py": "sha4",
        }

    monkeypatch.setattr(ds.PluginManager, "_repo_tree", classmethod(fake_tree))

    files = asyncio.run(ds.PluginManager._collect_download_files("plugins/demo", True))

    paths = [f["path"] for f in files]
    assert "plugins/demo/sub/mod.py" in paths
    assert "plugins/demo/sub/deep/x.py" in paths
    assert "plugins/other/__init__.py" not in paths, "不能收别的插件"


def test_collect_download_files_single_file(monkeypatch):
    ds = _data_source()

    async def fake_tree(_cls):
        return {"plugins/coser.py": "sha1", "plugins/coser/extra.py": "sha2"}

    monkeypatch.setattr(ds.PluginManager, "_repo_tree", classmethod(fake_tree))

    files = asyncio.run(
        ds.PluginManager._collect_download_files("plugins/coser.py", False)
    )

    assert [f["path"] for f in files] == ["plugins/coser.py"]


def test_collect_download_files_reports_missing(monkeypatch):
    ds = _data_source()

    async def fake_tree(_cls):
        return {"plugins/other/__init__.py": "sha1"}

    monkeypatch.setattr(ds.PluginManager, "_repo_tree", classmethod(fake_tree))

    with pytest.raises(ds.PluginError) as exc:
        asyncio.run(ds.PluginManager._collect_download_files("plugins/demo", True))

    assert "找不到" in exc.value.prompt


def test_repo_tree_is_cached(monkeypatch):
    """装多个插件时只列一次仓库。"""
    ds = _data_source()
    calls = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        return type(
            "R",
            (),
            {
                "status_code": 200,
                "json": lambda self: {
                    "tree": [{"path": "plugins/a.py", "type": "blob", "sha": "s"}]
                },
            },
        )()

    monkeypatch.setattr(ds.request, "get", fake_get)

    asyncio.run(ds.PluginManager._repo_tree())
    asyncio.run(ds.PluginManager._repo_tree())

    assert len(calls) == 1


def test_repo_tree_reports_bad_status(monkeypatch):
    ds = _data_source()

    async def fake_get(url, **kwargs):
        return type("R", (), {"status_code": 403, "json": lambda self: {}})()

    monkeypatch.setattr(ds.request, "get", fake_get)

    with pytest.raises(ds.PluginError) as exc:
        asyncio.run(ds.PluginManager._repo_tree())

    assert "403" in exc.value.prompt


def _fake_file_resp(payload):
    class _R:
        status_code = 200

        def json(self):
            return payload

    async def fake_get(url, **kwargs):
        return _R()

    return fake_get


def test_install_cleans_up_when_subdirectory_found(monkeypatch, tmp_path):
    """子目录报错要回滚，不留半成品。"""
    ds = _data_source()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path / "plugins")
    monkeypatch.setattr(
        ds.request,
        "get",
        _fake_file_resp(
            [{"path": "plugins/demo/sub", "type": "dir", "download_url": None}]
        ),
    )
    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "is_dir": True}},
        raising=False,
    )

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.install_plugin("演示", False))

    assert not (tmp_path / "plugins" / "demo").exists(), "半成品目录要清掉"


def test_reinstall_failure_keeps_previous_version(monkeypatch, tmp_path):
    """重装已有插件失败时，旧版本必须还在。

    install 走的是「先删后装」，不备份的话 clone 失败会把旧版本一起抹掉。
    """
    ds = _data_source()
    monkeypatch.chdir(tmp_path)
    plugins = tmp_path / "plugins"
    old_dir = plugins / "demo"
    old_dir.mkdir(parents=True)
    (old_dir / "__init__.py").write_text("# 旧版本\n", encoding="utf-8")

    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "is_dir": True}},
        raising=False,
    )

    async def boom(*_a, **_k):
        raise ds.PluginError("网络不通")

    monkeypatch.setattr(ds.PluginManager, "download_github_file", staticmethod(boom))
    monkeypatch.setattr(ds.request, "get", _fake_file_resp([]))

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.install_plugin("演示", False))

    assert old_dir.exists(), "旧版本目录不能丢"
    assert (old_dir / "__init__.py").read_text(encoding="utf-8") == "# 旧版本\n"


def test_new_install_failure_leaves_nothing(monkeypatch, tmp_path):
    """全新安装失败后不该留下空壳目录。"""
    ds = _data_source()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "is_dir": True}},
        raising=False,
    )

    async def boom(*_a, **_k):
        raise ds.PluginError("网络不通")

    monkeypatch.setattr(ds.PluginManager, "download_github_file", staticmethod(boom))
    monkeypatch.setattr(ds.request, "get", _fake_file_resp([]))

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.install_plugin("演示", False))

    assert not (tmp_path / "plugins" / "demo").exists()


# ------------------------------------- 14. 索引拉取要有超时与状态码检查


def _resp(status, payload=None, text=""):
    class _R:
        status_code = status

        def json(self):
            if payload is None:
                raise ValueError("Expecting value")
            return payload

    _R.text = text
    return _R()


def test_fresh_list_reports_status_code(monkeypatch):
    """4xx/5xx 要报状态码，而不是拿响应体去 json() 然后 JSONDecodeError。"""
    ds = _data_source()

    async def fake_get(url, **kwargs):
        return _resp(503)

    monkeypatch.setattr(ds.request, "get", fake_get)

    with pytest.raises(ds.PluginError) as exc:
        asyncio.run(ds.PluginManager.fresh_list())

    assert "503" in exc.value.prompt


def test_fresh_list_passes_index_timeout(monkeypatch):
    """索引只有几 KB，不该等满全局的 30s。"""
    ds = _data_source()
    seen = {}

    async def fake_get(url, **kwargs):
        seen.update(kwargs)
        return _resp(200, {"演示": {"path": "plugins.demo"}})

    monkeypatch.setattr(ds.request, "get", fake_get)

    asyncio.run(ds.PluginManager.fresh_list())

    assert seen.get("timeout") == _state().INDEX_TIMEOUT


def test_refresh_list_clears_meta_cache(monkeypatch):
    """手动刷新意味着「要看最新的」，适配版本缓存一并作废。"""
    ds = _data_source()

    async def fake_fetch(cls):
        cls.plugin_list = {"演示": {"path": "plugins.demo"}}

    monkeypatch.setattr(ds.PluginManager, "fresh_list", classmethod(fake_fetch))
    monkeypatch.setattr(_state(), "_meta_cache", {"https://github.com/x/y": (1e18, {})})
    monkeypatch.setattr(_state(), "_meta_failures", {"https://github.com/x/y": 1e18})
    monkeypatch.setattr(_state(), "_tree_cache", {"tree": (1e18, {"a": "b"})})

    asyncio.run(ds.PluginManager.refresh_list())

    assert _state()._meta_cache == {}, "刷新后 meta 缓存应清空"
    assert _state()._meta_failures == {}, "失败冷却也应清空"
    assert _state()._tree_cache == {}, "文件清单也要重列"


# --------------------------------------- 15. 安装锁不能只增不减


def test_install_lock_is_dropped_after_install(monkeypatch):
    ds = _data_source()
    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "is_dir": True}},
        raising=False,
    )
    monkeypatch.setattr(_state(), "PLUGINS_DIR", Path(".") / "plugins")

    async def fake_install(_cls, _name, _entry, _load):
        return None

    monkeypatch.setattr(ds.PluginManager, "_install_plugin", classmethod(fake_install))

    asyncio.run(ds.PluginManager.install_plugin("演示"))

    assert "演示" not in _state()._install_locks, "装完应释放锁对象"


def test_install_lock_is_dropped_after_failure(monkeypatch):
    ds = _data_source()
    monkeypatch.setattr(
        ds.PluginManager,
        "plugin_list",
        {"演示": {"path": "plugins.demo", "is_dir": True}},
        raising=False,
    )

    async def boom(_cls, _name, _entry, _load):
        raise ds.PluginError("炸了")

    monkeypatch.setattr(ds.PluginManager, "_install_plugin", classmethod(boom))

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager.install_plugin("演示"))

    assert "演示" not in _state()._install_locks, "失败也要释放锁对象"


# ------------------------------ 16. 运行时安装的依赖也要能被卸载


def test_register_requirements_records_owner(tmp_path, monkeypatch):
    """运行时装出来的插件要记账，否则卸载时 pip 包永久留下。"""
    _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "requirements.txt").write_text(
        "requests>=2.0\n# 注释\npydantic[email]==2.0\n", encoding="utf-8"
    )
    from ATRI import load as load_mod

    monkeypatch.setattr(load_mod, "package_requirements", {})
    monkeypatch.setattr(_load(), "package_requirements", load_mod.package_requirements)

    _deps().register_requirements(plugin_dir)

    assert _load().package_requirements["requests"] == ["demo"]
    assert _load().package_requirements["pydantic"] == ["demo"]


def test_register_requirements_is_idempotent(tmp_path):
    """同一个插件重复登记不该出现两条。"""
    _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "requirements.txt").write_text("requests\n", encoding="utf-8")

    _deps().register_requirements(plugin_dir)
    _deps().register_requirements(plugin_dir)

    assert _load().package_requirements["requests"].count("demo") == 1


def test_register_requirements_skips_missing_file(tmp_path):
    _data_source()
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()

    _deps().register_requirements(plugin_dir)  # 不该抛


# ------------------------------------ 17. 索引落盘，断网也能看到商店内容


def test_index_cache_roundtrip(tmp_path, monkeypatch):
    _data_source()
    monkeypatch.setattr(_state(), "INDEX_CACHE_FILE", tmp_path / "index.json")
    plugins = {
        "演示": _entries().normalize_entry(
            "演示", {"path": "plugins.demo", "docs": "d"}
        )
    }

    _state().save_index_cache(plugins)
    loaded = _state().load_index_cache()

    assert loaded["演示"]["path"] == "plugins.demo"


def test_index_cache_missing_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(_state(), "INDEX_CACHE_FILE", tmp_path / "nope.json")

    assert _state().load_index_cache() == {}


def test_index_cache_corrupt_returns_empty(tmp_path, monkeypatch):
    cache = tmp_path / "index.json"
    cache.write_text("{ 不是 json", encoding="utf-8")
    monkeypatch.setattr(_state(), "INDEX_CACHE_FILE", cache)

    assert _state().load_index_cache() == {}


def test_index_cache_version_mismatch_returns_empty(tmp_path, monkeypatch):
    """格式换了就作废旧缓存，别拿旧结构去喂新代码。"""
    cache = tmp_path / "index.json"
    cache.write_text(
        '{"version": 999, "plugins": {"演示": {"path": "x"}}}', encoding="utf-8"
    )
    monkeypatch.setattr(_state(), "INDEX_CACHE_FILE", cache)

    assert _state().load_index_cache() == {}


def test_fresh_list_writes_cache(tmp_path, monkeypatch):
    ds = _data_source()
    cache = tmp_path / "index.json"
    monkeypatch.setattr(_state(), "INDEX_CACHE_FILE", cache)

    async def fake_get(url, **kwargs):
        return _resp(200, {"演示": {"path": "plugins.demo"}})

    monkeypatch.setattr(ds.request, "get", fake_get)

    asyncio.run(ds.PluginManager.fresh_list())

    assert cache.is_file()
    assert _state().load_index_cache()["演示"]["path"] == "plugins.demo"


def test_ensure_list_falls_back_to_cache_when_offline(tmp_path, monkeypatch):
    """断网启动时不该是空白商店。"""
    ds = _data_source()
    monkeypatch.setattr(_state(), "INDEX_CACHE_FILE", tmp_path / "index.json")
    _state().save_index_cache(
        {"演示": _entries().normalize_entry("演示", {"path": "plugins.demo"})}
    )
    monkeypatch.setattr(ds.PluginManager, "plugin_list", {}, raising=False)

    async def offline(_cls):
        raise ds.PluginError("网络不通")

    monkeypatch.setattr(ds.PluginManager, "fresh_list", classmethod(offline))

    result = asyncio.run(ds.PluginManager.ensure_list())

    assert "演示" in result, "联网失败应退回落盘索引"


# ------------------------------------------ 18. res 资源也要能落盘


@pytest.mark.parametrize(
    "raw",
    [
        "res/text/fa_dian.json",
        "res/record/dinggong/01.mp3",
        "plugins/demo/__init__.py",
    ],
)
def test_download_target_accepts_res_and_plugins(raw, tmp_path, monkeypatch):
    """索引里 res 字段登记的资源在 res/ 下，不能一并按 plugins/ 拒绝。

    回归：路径校验最初只放行 plugins/，装带 res 的插件（钉宫语录、
    每日发电等）全部被误判为「路径越界」。
    """
    ds = _data_source()
    monkeypatch.chdir(tmp_path)

    target = ds.PluginManager._download_target(raw)

    assert target == (tmp_path / raw).resolve()


@pytest.mark.parametrize("raw", ["res/../config.yml", "plugins/../../res/x"])
def test_download_target_rejects_escape_from_res(raw, tmp_path, monkeypatch):
    """放行 res/ 不等于放宽校验：绕出去照样拒绝。"""
    ds = _data_source()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ds.PluginError):
        ds.PluginManager._download_target(raw)


# ----------------------------- 19. res 目录名带点时不能被当成单文件


def test_res_directory_with_dot_in_name(monkeypatch, tmp_path):
    """目录名带点不能被当单文件。

    回归：早年用 ``"." in res`` 判类型，``res/v1.0/files`` 这种含点的目录
    会被当单文件处理。改走 trees API 后按前缀展开，天然没有这个问题。
    """
    ds = _data_source()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_state(), "PLUGINS_DIR", tmp_path / "plugins")

    seen = []

    async def fake_download(file_list, _root=None):
        seen.extend(file_list)

    async def fake_tree(_cls):
        return {
            "res/v1.0/files/a.txt": "s1",
            "res/text/b.txt": "s2",
            "plugins/demo/__init__.py": "s3",
        }

    monkeypatch.setattr(ds.PluginManager, "_repo_tree", classmethod(fake_tree))
    monkeypatch.setattr(
        ds.PluginManager, "download_github_file", staticmethod(fake_download)
    )
    monkeypatch.setattr(_verify(), "validate_plugin_files", lambda *a: ["停在这里"])

    entry = ds.PluginEntry.from_mapping(
        "演示",
        {
            "path": "plugins.demo",
            "is_dir": True,
            "res": ["res/v1.0/files", "res/text/b.txt"],
        },
    )

    with pytest.raises(ds.PluginError):
        asyncio.run(ds.PluginManager._install_plugin("演示", entry, False))

    paths = [f["path"] for f in seen]
    assert "res/v1.0/files/a.txt" in paths, "含点的目录也要按前缀展开"
    assert "res/text/b.txt" in paths, "单文件也要收"
    assert "plugins/demo/__init__.py" in paths
