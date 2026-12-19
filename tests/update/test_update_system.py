"""系统插件（自身仓库）更新的回归。

原来的问题：
1. ``update_to_beta`` 用「stderr 非空」判断失败 —— ``git fetch`` 在真实远程下
   会把进度写进 stderr，成功也会被误判成失败；同时又完全没检查 returncode。
2. ``git reset --hard`` 直接丢弃本地未提交改动（config.yml、本地插件等）。
3. 任意一步失败后不回到更新前状态。
4. 在非 git 目录（如解压安装）执行 git 命令，只报一句「更新失败」。
"""

import asyncio
from pathlib import Path

import pytest


async def _no_deps(ds):
    raise AssertionError("不该走到这里")


def _ds():
    from ATRI.system.update import data_source

    return data_source


def _git():
    from ATRI.utils import git

    return git


# ------------------------------------------------------------ 成功判定


def test_git_result_uses_returncode_not_stderr(tmp_path):
    """关键回归：stderr 有输出但 returncode 为 0，必须算成功。

    用 ``git status`` 这类可能写 stderr 的命令难以稳定复现，这里直接验证
    GitResult 的语义由调用方按 ok 判断，而不是看 stderr 是否为空。
    """
    result = _git().GitResult(ok=True, stdout="", stderr="From github.com:foo/bar")

    assert result.ok is True
    assert result.detail  # 仍能取到信息用于日志


def test_git_result_ok_false_reports_detail():
    result = _git().GitResult(ok=False, stdout="", stderr="fatal: bad revision")

    assert result.ok is False
    assert "bad revision" in result.detail


# ---------------------------------------------------------- stash 保全


@pytest.mark.parametrize(
    ("tracked", "untracked", "expect_stash"),
    [
        (False, False, False),  # 干净工作区
        (True, False, True),  # 已跟踪文件有改动 → 备份
        (False, True, False),  # 只有未跟踪文件 → 不备份（reset --hard 不会删它们）
        (True, True, True),
    ],
)
def test_stash_only_backs_up_tracked_changes(
    monkeypatch, tracked, untracked, expect_stash
):
    """未跟踪文件不进 stash。

    真跑 `git status --porcelain --untracked-files=no` 时它们本就不出现；这里让
    fake 也遵守这个语义，否则测试会假装「未跟踪也会触发 stash」。
    """
    git = _git()
    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        if args[0] != "status":
            return git.GitResult(ok=True, stdout="", stderr="")
        listed = ""
        if tracked:
            listed += " M config.yml\n"
        if untracked and "--untracked-files=no" not in args:
            listed += "?? local.txt\n"
        return git.GitResult(ok=True, stdout=listed, stderr="")

    monkeypatch.setattr(git, "run_git", fake_git)

    created, _ = asyncio.run(git.stash_local_changes(".", message="test"))

    assert created is expect_stash
    pushed = any(c[0] == "stash" and "push" in c for c in calls)
    assert pushed is expect_stash
    if pushed:
        push_args = next(c for c in calls if c[0] == "stash")
        assert "--include-untracked" not in push_args


def test_stash_can_still_include_untracked_on_demand(monkeypatch):
    git = _git()
    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        if args[0] == "status":
            return git.GitResult(ok=True, stdout="?? local.txt\n", stderr="")
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake_git)

    created, _ = asyncio.run(
        git.stash_local_changes(".", message="test", include_untracked=True)
    )

    push_args = next(c for c in calls if c[0] == "stash")
    assert created is True
    assert "--include-untracked" in push_args


def test_has_local_changes_ignores_untracked_by_default(monkeypatch):
    git = _git()
    seen = []

    async def fake_git(*args, cwd=None):
        seen.append(args)
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake_git)

    assert asyncio.run(git.has_local_changes(".")) is False
    assert "--untracked-files=no" in seen[0]


def test_fetch_branch_fetches_only_target(monkeypatch):
    """更新只关心 origin/<branch>，不必 --all --tags 拖全仓库。"""
    git = _git()
    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake_git)

    asyncio.run(git.fetch_branch("dev", cwd="."))

    assert calls[0] == ("fetch", "--no-tags", "origin", "dev")


def test_update_fetches_only_its_branch(monkeypatch):
    ds = _ds()
    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout="abc\n", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    async def fake_deps(previous, current):
        return ds.DependencyResult(ok=True, changed=False)

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(ds, "in_container", lambda: False)
    monkeypatch.setattr(ds, "_ensure_dependencies", fake_deps)

    asyncio.run(ds.Updater._switch_to("dev", "测试版"))

    fetch_calls = [c for c in calls if c[0] == "fetch"]
    assert fetch_calls, "应当执行 fetch"
    assert "--all" not in fetch_calls[0], "不要拉全部分支"
    assert "dev" in fetch_calls[0]


def test_stash_reports_failure(monkeypatch):
    git = _git()

    async def fake_git(*args, cwd=None):
        if args[0] == "status":
            return git.GitResult(ok=True, stdout=" M f.txt", stderr="")
        return git.GitResult(ok=False, stdout="", stderr="stash boom")

    monkeypatch.setattr(git, "run_git", fake_git)

    created, _ = asyncio.run(git.stash_local_changes(".", message="test"))

    assert created is False


# -------------------------------------------------------------- 回滚


def test_switch_to_unknown_branch_rolls_back(monkeypatch):
    """切到不存在的分支要回到更新前的 commit。"""
    ds = _ds()
    state = {"head": "aaaa111"}
    commands = []

    async def fake_git(*args, cwd=None):
        commands.append(args)
        if args[0] == "rev-parse" and "--abbrev-ref" in args:
            return _git().GitResult(ok=True, stdout="main\n", stderr="")
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout=state["head"] + "\n", stderr="")
        if args[0] == "status":
            return _git().GitResult(ok=True, stdout="", stderr="")
        if args[0] == "fetch":
            return _git().GitResult(ok=True, stdout="", stderr="From github.com:x")
        if args[0] == "checkout":
            if "bad-branch" in args:
                return _git().GitResult(ok=False, stdout="", stderr="no such branch")
            return _git().GitResult(ok=True, stdout="", stderr="")
        if args[0] == "reset":
            target = args[-1]
            if target == "bad-branch":
                return _git().GitResult(ok=False, stdout="", stderr="unknown revision")
            state["head"] = target
            return _git().GitResult(ok=True, stdout="", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    msg = asyncio.run(ds.Updater._switch_to("bad-branch", "坏分支"))

    assert "更新失败" in msg
    # 失败后应尝试回到原分支/原 commit
    assert any(c[0] == "checkout" and "main" in c for c in commands)


def test_switch_to_fetch_failure_does_not_reset(monkeypatch):
    ds = _ds()
    commands = []

    async def fake_git(*args, cwd=None):
        commands.append(args)
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout="abc\n", stderr="")
        if args[0] == "status":
            return _git().GitResult(ok=True, stdout="", stderr="")
        if args[0] == "fetch":
            return _git().GitResult(ok=False, stdout="", stderr="network down")
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    msg = asyncio.run(ds.Updater._switch_to("main", "测试"))

    assert "更新失败" in msg
    assert "network down" in msg
    assert not any(c[0] == "reset" for c in commands), "fetch 失败不该动工作区"


def test_switch_to_success_mentions_stash(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout="abc\n", stderr="")
        if args[0] == "status":
            return _git().GitResult(ok=True, stdout=" M f.txt", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    msg = asyncio.run(ds.Updater._switch_to("main", "测试"))

    assert "更新完成" in msg
    assert "stash" in msg, "备份了本地改动就要告诉用户在哪"


# ------------------------------------------------------- 非 git 目录


def test_update_rejects_non_git_dir(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=False, stdout="", stderr="not a git repository")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    assert "不是 git 仓库" in asyncio.run(ds.Updater.update())
    assert "不是 git 仓库" in asyncio.run(ds.Updater.update("dev"))


def test_update_to_beta_uses_dev_branch(monkeypatch):
    """测试版走 dev 分支，与正式版（main）区分。"""
    ds = _ds()
    seen = {}

    async def fake_switch(branch, label):
        seen["branch"] = branch
        return "更新完成"

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=True, stdout="true\n", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(
        ds.Updater, "_switch_to", classmethod(lambda cls, b, lb: fake_switch(b, lb))
    )

    asyncio.run(ds.Updater.update("dev"))

    assert seen["branch"] == "dev"


def test_fetch_success_with_stderr_is_not_failure(monkeypatch):
    """核心回归：fetch 成功但 stderr 有进度输出，不能被判成失败。

    旧实现是 `if stderr1: return "更新失败"`，真实远程 fetch 会打印
    `From github.com:...`，导致明明成功也报失败。
    """
    ds = _ds()
    commands = []

    async def fake_git(*args, cwd=None):
        commands.append(args)
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout="abc123\n", stderr="")
        if args[0] == "status":
            return _git().GitResult(ok=True, stdout="", stderr="")
        if args[0] == "fetch":
            # returncode 0 但 stderr 有内容
            return _git().GitResult(
                ok=True, stdout="", stderr="From github.com:lokyoh/ATRI-LK\n"
            )
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    msg = asyncio.run(ds.Updater._switch_to("main", "测试"))

    assert "更新失败" not in msg, "fetch 成功不应被判失败"
    assert "更新完成" in msg
    assert any(c[0] == "reset" for c in commands), "应当继续执行 reset"


# ------------------------------------------------- 依赖文件变化才安装


def test_dependency_files_changed_detects_diff(monkeypatch):
    ds = _ds()
    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        return _git().GitResult(ok=True, stdout="poetry.lock\n", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    assert asyncio.run(ds._dependency_files_changed("aaa", "bbb")) is True
    # 只对比依赖清单，不要全仓库 diff
    assert calls and "pyproject.toml" in calls[0]


def test_dependency_files_unchanged(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    assert asyncio.run(ds._dependency_files_changed("aaa", "bbb")) is False


@pytest.mark.parametrize(("prev", "cur"), [("", "bbb"), ("aaa", ""), ("", "")])
def test_missing_commit_treated_as_changed(monkeypatch, prev, cur):
    """取不到 commit 时保守认为变了：宁可多装一次也别漏装。"""
    ds = _ds()

    assert asyncio.run(ds._dependency_files_changed(prev, cur)) is True


def test_skip_install_when_no_change(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)

    result = asyncio.run(ds._ensure_dependencies("aaa", "bbb"))

    assert result.ok is True
    assert result.changed is False


def test_missing_poetry_reports_manual_action(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=True, stdout="poetry.lock\n", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(ds.shutil, "which", lambda _: None)

    result = asyncio.run(ds._ensure_dependencies("aaa", "bbb"))

    assert result.ok is False
    assert result.changed is True
    assert "poetry" in result.message


# ------------------------------------------- 锁文件不同步时自动重新生成


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (
            "pyproject.toml changed significantly since poetry.lock was "
            "last generated. Run `poetry lock` to fix the lock file.",
            True,
        ),
        ("network unreachable", False),
        ("", False),
    ],
)
def test_lock_out_of_sync_detection(stderr, expected):
    assert _ds()._lock_out_of_sync(stderr) is expected


def test_lock_desync_triggers_relock(monkeypatch):
    """install 因锁文件不同步失败时，应自动 poetry lock 后重试。"""
    ds = _ds()
    steps = []
    state = {"attempt": 0}

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=True, stdout="poetry.lock\n", stderr="")

    class FakeProc:
        def __init__(self, rc):
            self.returncode = rc

    async def fake_install():
        state["attempt"] += 1
        steps.append("install")
        if state["attempt"] == 1:
            return FakeProc(1), "pyproject.toml changed significantly since poetry.lock"
        return FakeProc(0), ""

    async def fake_poetry(*args):
        steps.append(("poetry", args))
        return ds.DependencyResult(ok=True, changed=True)

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(ds.shutil, "which", lambda _: "/usr/bin/poetry")
    monkeypatch.setattr(ds, "_spawn_poetry_install", fake_install)
    monkeypatch.setattr(ds, "_run_poetry", fake_poetry)

    result = asyncio.run(ds._ensure_dependencies("aaa", "bbb"))

    assert result.ok is True
    assert ("poetry", ("lock",)) in steps, "应执行 poetry lock"
    assert state["attempt"] == 2, "应重试一次 install"


def test_relock_failure_reports_action(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        return _git().GitResult(ok=True, stdout="poetry.lock\n", stderr="")

    class FakeProc:
        returncode = 1

    async def fake_install():
        return FakeProc(), "pyproject.toml changed significantly since poetry.lock"

    async def fake_poetry(*args):
        return ds.DependencyResult(ok=False, changed=True, message="lock failed")

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(ds.shutil, "which", lambda _: "/usr/bin/poetry")
    monkeypatch.setattr(ds, "_spawn_poetry_install", fake_install)
    monkeypatch.setattr(ds, "_run_poetry", fake_poetry)

    result = asyncio.run(ds._ensure_dependencies("aaa", "bbb"))

    assert result.ok is False
    assert "poetry lock" in result.message


# ------------------------------------------- 容器部署：自动更新 + 自动重启


def _dep():
    from ATRI.system.update import deployment

    return deployment


def _switch_to_with(monkeypatch, ds, *, container=True, deps_ok=True, mounted=True):
    """把 _switch_to 的外部依赖都替换掉，只留待测逻辑。"""
    calls = {"deps": 0}

    async def fake_git(*args, cwd=None):
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout="abc\n", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    async def fake_deps(previous, current):
        calls["deps"] += 1
        return ds.DependencyResult(ok=deps_ok, changed=True, message="装不上")

    async def fake_backup(previous, branch, target):
        return ""

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(ds, "_ensure_dependencies", fake_deps)
    monkeypatch.setattr(ds, "_prepare_update_backup", fake_backup)
    monkeypatch.setattr(ds, "in_container", lambda: container)
    monkeypatch.setattr(ds, "code_mounted", lambda: mounted)
    return calls


def test_in_container_detects_docker_marker(monkeypatch):
    dep = _dep()
    monkeypatch.setattr(dep, "CONTAINER_MARKERS", ("/.dockerenv",), raising=False)
    monkeypatch.setattr(dep.Path, "exists", lambda self: True)

    assert dep.in_container() is True


def test_in_container_detects_kubernetes_env(monkeypatch):
    dep = _dep()
    monkeypatch.setattr(dep.Path, "exists", lambda self: False)
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")

    assert dep.in_container() is True


def test_in_container_supports_explicit_switch(monkeypatch):
    dep = _dep()
    monkeypatch.setattr(dep.Path, "exists", lambda self: False)
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setenv("ATRI_IN_CONTAINER", "1")

    assert dep.in_container() is True


def test_in_container_false_on_plain_host(monkeypatch):
    dep = _dep()
    monkeypatch.setattr(dep.Path, "exists", lambda self: False)
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.delenv("ATRI_IN_CONTAINER", raising=False)

    assert dep.in_container() is False


def test_code_mounted_reads_mountinfo(monkeypatch):
    dep = _dep()
    target = str(Path.cwd().resolve())
    monkeypatch.setattr(dep, "_mount_points", lambda: {target})

    assert dep.code_mounted() is True


def test_code_not_mounted_without_entry(monkeypatch):
    dep = _dep()
    monkeypatch.setattr(dep, "_mount_points", lambda: {"/other"})

    assert dep.code_mounted() is False


def test_restart_argv_prefers_entrypoint(monkeypatch, tmp_path):
    dep = _dep()
    entry = tmp_path / "entry.py"
    entry.write_text("", encoding="utf-8")
    monkeypatch.setenv(dep.ENTRYPOINT_ENV, str(entry))

    argv = dep.restart_argv()

    assert argv[1] == str(entry), "重启要先走启动脚本，才能在起应用前对齐依赖"


def test_restart_argv_without_entrypoint_reuses_process(monkeypatch):
    dep = _dep()
    monkeypatch.delenv(dep.ENTRYPOINT_ENV, raising=False)

    argv = dep.restart_argv()

    assert argv[0] == dep.sys.executable
    assert argv[1:] == list(dep.sys.argv)


def test_update_refuses_when_container_without_entrypoint(monkeypatch):
    """容器里没有启动脚本时不能硬更新——重启时没人对齐依赖。"""
    ds = _ds()

    async def fake_repo(*args, **kwargs):
        return True

    monkeypatch.setattr(_git(), "is_git_repo", fake_repo)
    monkeypatch.setattr(ds, "in_container", lambda: True)
    monkeypatch.setattr(ds, "entrypoint_path", lambda: None)
    monkeypatch.setattr(ds, "update_hint", lambda: "去宿主机更新")

    assert asyncio.run(ds.Updater.update("dev")) == "去宿主机更新"


def test_update_in_container_skips_poetry(monkeypatch):
    """容器里更新代码，但依赖交给启动脚本，不在运行中的容器里装包。"""
    ds = _ds()
    calls = _switch_to_with(monkeypatch, ds, container=True)

    message = asyncio.run(ds.Updater._switch_to("dev", "测试版"))

    assert calls["deps"] == 0, "容器部署不应执行 poetry install"
    assert "自动对齐" in message
    assert "手动重启" in message


def test_update_asks_user_to_restart_by_command(monkeypatch):
    """重启保持手动：只提示 /重启，不自己 exec。"""
    ds = _ds()
    _switch_to_with(monkeypatch, ds, container=True)

    message = asyncio.run(ds.Updater._switch_to("dev", "测试版"))

    assert "/重启" in message


def test_update_outside_container_installs_deps(monkeypatch):
    ds = _ds()
    calls = _switch_to_with(monkeypatch, ds, container=False)

    message = asyncio.run(ds.Updater._switch_to("dev", "测试版"))

    assert calls["deps"] == 1, "普通部署仍要自己补依赖"
    assert "手动重新启动" in message


def test_update_warns_when_code_not_mounted(monkeypatch):
    ds = _ds()
    _switch_to_with(monkeypatch, ds, container=True, mounted=False)

    message = asyncio.run(ds.Updater._switch_to("dev", "测试版"))

    assert "挂载卷" in message


def test_update_failure_reports_error(monkeypatch):
    ds = _ds()

    async def fake_git(*args, cwd=None):
        if args[0] == "fetch":
            return _git().GitResult(ok=False, stdout="", stderr="boom")
        if args[0] == "rev-parse":
            return _git().GitResult(ok=True, stdout="abc\n", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(ds, "in_container", lambda: True)
    monkeypatch.setattr(ds, "code_mounted", lambda: True)

    message = asyncio.run(ds.Updater._switch_to("dev", "测试版"))

    assert "更新失败" in message


def test_switch_channel_updates_and_reports(monkeypatch):
    ds = _ds()
    seen = {}

    async def fake_update(branch):
        seen["branch"] = branch
        return "ok"

    monkeypatch.setattr(ds.Updater, "update", fake_update)
    monkeypatch.setattr(
        ds.config(), "set", lambda key, value: seen.setdefault(key, value)
    )

    assert asyncio.run(ds.Updater.switch_channel("dev")) == "ok"
    assert seen["channel"] == "dev"


def test_check_notes_container_deployment(monkeypatch):
    ds = _ds()

    class FakeLatest:
        version = "YHN-LK0-025"
        update_time = "2026-11-07"
        info = "说明"

    class FakeCheck:
        @staticmethod
        async def get_latest_info(force: bool = False):
            return FakeLatest()

    monkeypatch.setattr(ds, "CheckUpdate", FakeCheck)
    monkeypatch.setattr(ds, "in_container", lambda: True)

    text = str(asyncio.run(ds.Updater.check()))

    assert "容器部署" in text
