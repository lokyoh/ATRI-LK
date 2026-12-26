"""J15：重装 GitHub 插件失败时保留并恢复旧版本。"""

import asyncio

import pytest

from ATRI.exceptions import PluginError
from ATRI.utils.git import GitResult


def _installer():
    from ATRI.system.plugin_store import installer

    return installer


def _setup(monkeypatch, tmp_path):
    installer = _installer()
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    target = plugins / "demo"
    target.mkdir()
    (target / "__init__.py").write_text("old\n", encoding="utf-8")
    (target / "keep.txt").write_text("old-keep\n", encoding="utf-8")
    monkeypatch.setattr(installer.state, "PLUGINS_DIR", plugins)
    return installer, target


def test_reinstall_replaces_old_dir_and_drops_backup(monkeypatch, tmp_path):
    installer, target = _setup(monkeypatch, tmp_path)

    async def fake_clone(repo, path):
        path.mkdir()
        (path / "__init__.py").write_text("new\n", encoding="utf-8")
        return GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(installer.git, "clone", fake_clone)

    result = asyncio.run(
        installer.install_github_plugin(None, "https://github.com/u/demo")
    )

    assert result == str(target)
    assert (target / "__init__.py").read_text(encoding="utf-8") == "new\n"
    assert not (target / "keep.txt").exists()


def test_reinstall_failure_restores_old_version(monkeypatch, tmp_path):
    installer, target = _setup(monkeypatch, tmp_path)

    async def fake_clone(repo, path):
        # 模拟克隆出半截文件后失败：清理逻辑不能把旧版本一起赔进去
        path.mkdir()
        (path / "__init__.py").write_text("broken\n", encoding="utf-8")
        return GitResult(ok=False, stdout="", stderr="network down")

    monkeypatch.setattr(installer.git, "clone", fake_clone)

    with pytest.raises(PluginError, match="Git clone 失败"):
        asyncio.run(installer.install_github_plugin(None, "https://github.com/u/demo"))

    assert (target / "__init__.py").read_text(encoding="utf-8") == "old\n"
    assert (target / "keep.txt").read_text(encoding="utf-8") == "old-keep\n"


def test_backup_failure_aborts_install_and_keeps_old(monkeypatch, tmp_path):
    installer, target = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(installer.transaction, "backup_plugin_dir", lambda path: None)
    called = []

    async def fake_clone(repo, path):
        called.append(repo)
        return GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(installer.git, "clone", fake_clone)

    with pytest.raises(PluginError, match="备份旧插件目录"):
        asyncio.run(installer.install_github_plugin(None, "https://github.com/u/demo"))

    assert called == []
    assert (target / "__init__.py").read_text(encoding="utf-8") == "old\n"
