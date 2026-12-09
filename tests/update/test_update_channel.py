"""更新插件按分支区分正式版 / 测试版。

- 通道由插件配置 ``channel`` 决定：``main`` 正式版、``dev`` 测试版
- ``/更新`` 共用一条指令：不带参数按配置通道，带分支名可直接指定
- ``/切换更新通道`` 改配置并立即同步到该分支
- 目标是**分支**而非 tag，切过去后对齐到 ``origin/<分支>`` 最新提交
"""

import asyncio

import pytest


def _ds():
    from ATRI.system.update import data_source

    return data_source


def _cfg():
    from ATRI.system.update import config

    return config


def _git():
    from ATRI.utils import git

    return git


# ---------------------------------------------------------------- 配置


def test_channel_defaults_to_official():
    cfg = _cfg()

    assert cfg.OFFICIAL_BRANCH == "main"
    assert cfg.BETA_BRANCH == "dev"
    assert cfg.UpdateConfig._fields["channel"].default == "main"


def test_channel_options_cover_both_branches():
    cfg = _cfg()
    options = cfg.UpdateConfig._fields["channel"].options

    values = {o["value"] for o in options}
    assert values == {cfg.OFFICIAL_BRANCH, cfg.BETA_BRANCH}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("main", "main"),
        ("dev", "dev"),
        ("   ", "main"),
        ("beta", "main"),
        (None, "main"),
    ],
)
def test_branch_falls_back_to_official(monkeypatch, raw, expected):
    """非法/空值回落到正式版，不会把仓库切到不存在的分支。"""
    cfg = _cfg()
    setting = cfg.UpdateConfig("update-test-channel", auto_save=False)
    setting._data["channel"] = raw

    assert setting.branch == expected


def test_is_beta_flag():
    cfg = _cfg()
    setting = cfg.UpdateConfig("update-test-beta", auto_save=False)
    setting._data["channel"] = "dev"

    assert setting.is_beta is True


# ---------------------------------------------------- switch_channel


def test_switch_channel_rejects_unknown():
    ds = _ds()

    msg = asyncio.run(ds.Updater.switch_channel("nonsense"))

    assert "未知通道" in msg


def test_switch_channel_updates_config_and_syncs(monkeypatch):
    ds = _ds()
    cfg = _cfg()
    setting = cfg.UpdateConfig("update-test-switch", auto_save=False)
    monkeypatch.setattr(ds, "config", lambda: setting)

    synced = {}

    async def fake_update(branch=None):
        synced["branch"] = branch
        return "更新完成"

    monkeypatch.setattr(
        ds.Updater, "update", classmethod(lambda cls, branch=None: fake_update(branch))
    )

    msg = asyncio.run(ds.Updater.switch_channel("dev"))

    assert setting.get("channel") == "dev"
    assert synced["branch"] == "dev"
    assert msg == "更新完成"


def test_update_uses_configured_branch(monkeypatch):
    ds = _ds()
    cfg = _cfg()
    setting = cfg.UpdateConfig("update-test-branch", auto_save=False)
    setting._data["channel"] = "dev"
    monkeypatch.setattr(ds, "config", lambda: setting)

    seen = {}

    async def fake_git(*args, cwd=None):
        if args[0] == "rev-parse" and "--is-inside-work-tree" in args:
            return _git().GitResult(ok=True, stdout="true\n", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    async def fake_switch(branch, label):
        seen["branch"] = branch
        return "ok"

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(
        ds.Updater, "_switch_to", classmethod(lambda cls, b, lb: fake_switch(b, lb))
    )

    asyncio.run(ds.Updater.update())

    assert seen["branch"] == "dev", "应按配置通道选分支"


def test_update_accepts_explicit_branch(monkeypatch):
    ds = _ds()

    seen = {}

    async def fake_git(*args, cwd=None):
        if args[0] == "rev-parse" and "--is-inside-work-tree" in args:
            return _git().GitResult(ok=True, stdout="true\n", stderr="")
        return _git().GitResult(ok=True, stdout="", stderr="")

    async def fake_switch(branch, label):
        seen["branch"] = branch
        return "ok"

    monkeypatch.setattr(_git(), "run_git", fake_git)
    monkeypatch.setattr(
        ds.Updater, "_switch_to", classmethod(lambda cls, b, lb: fake_switch(b, lb))
    )

    asyncio.run(ds.Updater.update("main"))

    assert seen["branch"] == "main", "显式指定的分支应优先于配置"


# ------------------------------------------------- _switch_to 分支语义


def _patch_git(monkeypatch, *, checkout_ok=True, reset_ok=True):
    git = _git()
    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        name = args[0]
        if name == "rev-parse" and "--abbrev-ref" in args:
            return git.GitResult(ok=True, stdout="dev\n", stderr="")
        if name == "rev-parse":
            return git.GitResult(ok=True, stdout="oldcommit\n", stderr="")
        if name == "fetch":
            return git.GitResult(ok=True, stdout="", stderr="")
        if name == "checkout":
            if not checkout_ok:
                return git.GitResult(ok=False, stdout="", stderr="checkout failed")
            return git.GitResult(ok=True, stdout="", stderr="")
        if name == "reset":
            if not reset_ok:
                return git.GitResult(ok=False, stdout="", stderr="reset failed")
            return git.GitResult(ok=True, stdout="", stderr="")
        if name == "status":
            return git.GitResult(ok=True, stdout="", stderr="")
        if name == "diff":
            return git.GitResult(ok=True, stdout="", stderr="")
        return git.GitResult(ok=True, stdout="", stderr="")

    monkeypatch.setattr(git, "run_git", fake_git)
    return calls


def test_switch_to_checks_out_branch_then_resets(monkeypatch):
    """顺序必须是「先切分支，再对齐到远程分支」，不能只 reset。"""
    ds = _ds()
    calls = _patch_git(monkeypatch)

    asyncio.run(ds.Updater._switch_to("main", "main"))

    names = [c[0] for c in calls]
    assert "checkout" in names, "应切换分支"
    assert "reset" in names

    co_idx = names.index("checkout")
    rs_idx = names.index("reset")
    assert co_idx < rs_idx, "先 checkout 再 reset"

    checkout_call = calls[co_idx]
    assert "main" in checkout_call
    reset_call = calls[rs_idx]
    assert "origin/main" in reset_call, "应对齐到远程分支而非本地残留"


def test_switch_to_restores_branch_on_checkout_failure(monkeypatch):
    """切换失败要退回原分支，不能把用户停在半路。"""
    ds = _ds()
    calls = _patch_git(monkeypatch, checkout_ok=False)

    msg = asyncio.run(ds.Updater._switch_to("main", "main"))

    assert "更新失败" in msg
    checkouts = [c for c in calls if c[0] == "checkout"]
    assert len(checkouts) >= 2, "失败后应有切回原分支的动作"
    assert "dev" in checkouts[-1], "应切回更新前所在分支"


def test_switch_to_rolls_back_on_reset_failure(monkeypatch):
    ds = _ds()
    _patch_git(monkeypatch, reset_ok=False)

    msg = asyncio.run(ds.Updater._switch_to("main", "main"))

    assert "更新失败" in msg or "已回滚" in msg
