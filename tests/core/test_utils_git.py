"""``ATRI/utils/git.py`` 的回归。

这个模块是「系统更新」与「插件商店」共用的 git 操作层。抽取前两处各写一套：
一处用 ``create_subprocess_shell`` 拼字符串、失败抛异常；另一处用
``create_subprocess_exec`` 传参、返回结果对象。统一后的约定：

- 一律 ``create_subprocess_exec`` 传参数列表（不经 shell，免注入面）
- 一律按退出码判断成败，不看 stderr
- 一律返回 ``GitResult``，不抛异常
"""

import asyncio

import pytest


def _git():
    from ATRI.utils import git

    return git


def test_git_result_truthiness():
    git = _git()

    assert bool(git.GitResult(ok=True, stdout="", stderr="")) is True
    assert bool(git.GitResult(ok=False, stdout="", stderr="x")) is False


def test_git_result_detail_prefers_stderr():
    git = _git()

    result = git.GitResult(ok=False, stdout="out", stderr="err")

    assert result.detail == "err"


def test_git_result_detail_falls_back_to_stdout():
    git = _git()

    assert git.GitResult(ok=True, stdout="out", stderr="").detail == "out"


def test_run_git_reports_real_command(monkeypatch, tmp_path):
    """``GitResult.command`` 要能还原实际执行的命令，便于日志排查。"""
    git = _git()

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return (b"", b"")

    async def fake_exec(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    result = asyncio.run(git.run_git("status", "--porcelain", cwd=tmp_path))

    assert result.ok is True
    assert result.command == "git status --porcelain"


def test_run_git_ok_even_when_stderr_not_empty(monkeypatch):
    """退出码 0 即成功，stderr 有内容不算失败（fetch/clone 会打进度）。"""
    git = _git()

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return (b"", b"From github.com:foo/bar\n")

    async def fake_exec(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    result = asyncio.run(git.run_git("fetch", "--all"))

    assert result.ok is True
    assert result.stderr  # 信息仍在


def test_run_git_fails_on_nonzero(monkeypatch):
    git = _git()

    class FakeProc:
        returncode = 128

        async def communicate(self):
            return (b"", b"fatal: bad")

    async def fake_exec(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    result = asyncio.run(git.run_git("reset", "--hard", "nope"))

    assert result.ok is False
    assert "fatal: bad" in result.detail


def test_run_git_missing_binary_returns_result(monkeypatch):
    """没有 git 时返回失败结果而不是抛异常。"""
    git = _git()

    async def fake_exec(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    result = asyncio.run(git.run_git("status"))

    assert result.ok is False
    assert "git" in result.detail


def test_run_git_uses_exec_not_shell(monkeypatch):
    """必须走 exec 传参数列表：shell 解析会让仓库名里的特殊字符变成注入面。"""
    git = _git()
    seen = {}

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return (b"", b"")

    async def fake_exec(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    asyncio.run(git.run_git("clone", "https://github.com/a/b", "plugins/x"))

    assert seen["args"][0] == "git"
    assert seen["args"][1] == "clone"
    # exec 模式下每个参数独立传递，不会被拼成一条字符串
    assert seen["args"][2] == "https://github.com/a/b"
    assert "shell" not in seen["kwargs"]


# ---------------------------------------------------------- 高层封装


def test_head_commit_returns_empty_on_failure(monkeypatch):
    git = _git()

    async def fake(*args, cwd=None):
        return git.GitResult(ok=False, stdout="", stderr="no git")

    monkeypatch.setattr(git, "run_git", fake)

    assert asyncio.run(git.head_commit(".")) == ""


def test_head_commit_strips_newline(monkeypatch):
    git = _git()

    async def fake(*args, cwd=None):
        return git.GitResult(ok=True, stdout="abc123\n", stderr="")

    monkeypatch.setattr(git, "run_git", fake)

    assert asyncio.run(git.head_commit(".")) == "abc123"


def test_rollback_to_empty_commit_is_noop(monkeypatch):
    git = _git()
    calls = []

    async def fake(*args, cwd=None):
        calls.append(args)
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake)

    assert asyncio.run(git.rollback_to("")) is False
    assert calls == []


def test_rollback_to_returns_true_on_success(monkeypatch):
    git = _git()

    async def fake(*args, cwd=None):
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake)

    assert asyncio.run(git.rollback_to("abc123")) is True


def test_is_git_repo_requires_true_output(monkeypatch):
    git = _git()

    async def fake_true(*args, cwd=None):
        return git.GitResult(ok=True, stdout="true\n", stderr="")

    monkeypatch.setattr(git, "run_git", fake_true)
    assert asyncio.run(git.is_git_repo(".")) is True

    async def fake_false(*args, cwd=None):
        return git.GitResult(ok=False, stdout="", stderr="not a repo")

    monkeypatch.setattr(git, "run_git", fake_false)
    assert asyncio.run(git.is_git_repo(".")) is False


def test_fetch_all_includes_tags():
    import inspect

    source = inspect.getsource(_git().fetch_all)

    assert "--tags" in source


@pytest.mark.parametrize(
    "name",
    [
        "run_git",
        "is_git_repo",
        "head_commit",
        "clone",
        "pull",
        "fetch_all",
        "reset_hard",
        "stash_local_changes",
        "rollback_to",
    ],
)
def test_public_api_present(name):
    """两个调用方都依赖这些入口，删改要同步。"""
    assert hasattr(_git(), name)
