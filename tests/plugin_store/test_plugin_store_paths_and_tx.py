"""插件商店的路径与事务加固。

* ``repo_name`` 只取仓库地址最后一段，``.../..`` 的落点就是项目根——随后
  ``safe_rmtree`` 会把它整个删掉；
* ``restore_plugin_dir`` 先删后拷，拷贝失败旧版本一起赔进去；
* ``run_command`` 没有超时，pip 卡死会一直握着全局安装锁。
"""

from __future__ import annotations

import asyncio
import subprocess

import pytest

from ATRI.exceptions import PluginError


def _entries():
    from ATRI.system.plugin_store import entries

    return entries


def _paths():
    from ATRI.system.plugin_store import paths

    return paths


def _transaction():
    from ATRI.system.plugin_store import transaction

    return transaction


def _deps():
    from ATRI.system.plugin_store import deps

    return deps


class TestRepoNameWhitelist:
    @pytest.mark.parametrize(
        "repo",
        [
            "https://github.com/u/..",
            "https://github.com/u/C:",
            "https://github.com/u/.git",
        ],
    )
    def test_escape_names_rejected(self, repo):
        with pytest.raises(PluginError):
            _entries().repo_name(repo)

    def test_normal_names_kept(self):
        entries = _entries()
        assert entries.repo_name("https://github.com/u/anti_effort") == "anti_effort"
        assert entries.repo_name("https://github.com/u/x.git") == "x"

    def test_target_path_rejects_parent(self, monkeypatch, tmp_path):
        entries = _entries()
        monkeypatch.setattr(entries.state, "PLUGINS_DIR", tmp_path / "plugins")
        entry = entries.PluginEntry.from_mapping(
            "demo", {"repo": "https://github.com/u/.."}
        )
        with pytest.raises(PluginError):
            _ = entry.target_path


class TestToPluginPathRejectsParent:
    @pytest.mark.parametrize("raw", ["../../etc", "plugins/../../x", "../x.py"])
    def test_parent_segments_rejected(self, raw):
        with pytest.raises(PluginError):
            _entries().to_plugin_path(raw)

    def test_dotted_module_still_works(self):
        entries = _entries()
        assert entries.to_plugin_path("plugins.demo").parts[-1] == "demo"
        assert entries.to_plugin_path("plugins.demo.py").suffix == ".py"


class TestDownloadTargetScope:
    def test_scope_narrows_to_plugin_dir(self, monkeypatch, tmp_path):
        paths = _paths()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(paths.state, "PLUGINS_DIR", tmp_path / "plugins")
        (tmp_path / "plugins" / "a").mkdir(parents=True)
        (tmp_path / "plugins" / "b").mkdir(parents=True)

        assert (
            paths.download_target("plugins/a/x.py", tmp_path / "plugins" / "a")
            == (tmp_path / "plugins" / "a" / "x.py").resolve()
        )
        with pytest.raises(PluginError):
            paths.download_target("plugins/b/y.py", tmp_path / "plugins" / "a")

    def test_traversal_rejected(self):
        paths = _paths()
        for bad in ("../../config.yml", "/etc/passwd", "C:/x", ""):
            with pytest.raises(PluginError):
                paths.download_target(bad)


class TestRestoreIsAtomic:
    def test_restore_survives_copy_failure(self, monkeypatch, tmp_path):
        """拷贝失败时旧目录必须还在：先删后拷会把它赔掉。"""
        transaction = _transaction()
        backup = tmp_path / "backup" / "demo"
        backup.mkdir(parents=True)
        (backup / "ok.py").write_text("x", encoding="utf-8")

        target = tmp_path / "plugins" / "demo"
        target.mkdir(parents=True)
        (target / "old.py").write_text("old", encoding="utf-8")

        def boom(*args, **kwargs):
            raise OSError("磁盘满")

        monkeypatch.setattr(transaction.shutil, "copytree", boom)
        assert transaction.restore_plugin_dir(backup, target) is False
        assert (target / "old.py").is_file(), "旧版本被删掉了"

    def test_restore_replaces_content(self, tmp_path):
        transaction = _transaction()
        backup = tmp_path / "backup" / "demo"
        backup.mkdir(parents=True)
        (backup / "new.py").write_text("new", encoding="utf-8")

        target = tmp_path / "plugins" / "demo"
        target.mkdir(parents=True)
        (target / "old.py").write_text("old", encoding="utf-8")

        assert transaction.restore_plugin_dir(backup, target) is True
        assert (target / "new.py").is_file()
        assert not (target / "old.py").exists()
        assert not (tmp_path / "plugins" / ".demo.restore").exists()

    def test_missing_backup_reports_false(self, tmp_path):
        assert _transaction().restore_plugin_dir(None, tmp_path / "x") is False


class TestRunCommandTimeout:
    def test_timeout_kills_process(self):
        deps = _deps()
        code = "import time; time.sleep(30)"
        with pytest.raises(subprocess.TimeoutExpired):
            asyncio.run(deps.run_command(["python", "-c", code], timeout=0.3))

    def test_normal_exit_ok(self):
        stdout, _ = asyncio.run(_deps().run_command(["python", "-c", "print('hi')"]))
        assert "hi" in stdout


class TestInstallLockRefCount:
    def test_lock_survives_while_referenced(self):
        from ATRI.system.plugin_store import state

        state._install_locks = {}
        first = state.install_lock_for("demo")
        second = state.install_lock_for("demo")
        assert first is second
        state.release_install_lock("demo")
        assert state.install_lock_for("demo") is first, "还有引用就换锁=互斥失效"
        state.release_install_lock("demo")
        state.release_install_lock("demo")
        assert "demo" not in state._install_locks
