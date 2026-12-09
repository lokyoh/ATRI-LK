"""页首「可更新版本」的回归。

依赖三处：
- ``CheckUpdate.get_latest_info`` 带缓存，页首刷新不会反复打 GitHub API
- ``ApiDataSource.get_version_info`` 汇总当前版本 / 最新版本 / 是否可更新
- ``/main/get_version_info`` 与 ``/configure/update`` 两个接口
"""

import asyncio
import time

import pytest


def _check_update():
    from ATRI.utils import check_update

    return check_update


def _data_source():
    from ATRI.system.webapi.api.tabs.main.data_source import ApiDataSource

    return ApiDataSource


@pytest.fixture(autouse=True)
def _clear_cache():
    _check_update().CheckUpdate.clear_cache()
    yield
    _check_update().CheckUpdate.clear_cache()


def _release(name: str = "YHN-LK0-099 Patch9"):
    return {
        "name": name,
        "tag_name": "0.99.9",
        "updated_at": "2026-01-01T00:00:00Z",
        "body": "- 测试更新说明",
    }


# ------------------------------------------------------------ 缓存


def test_latest_info_is_cached(monkeypatch):
    cu = _check_update()
    calls = []

    async def fake_fetch():
        calls.append(1)
        return [_release()]

    monkeypatch.setattr(cu.CheckUpdate, "_get_release_info", staticmethod(fake_fetch))

    asyncio.run(cu.CheckUpdate.get_latest_info())
    asyncio.run(cu.CheckUpdate.get_latest_info())
    asyncio.run(cu.CheckUpdate.get_latest_info())

    assert len(calls) == 1, "缓存期内不应重复请求 GitHub"


def test_force_bypasses_cache(monkeypatch):
    cu = _check_update()
    calls = []

    async def fake_fetch():
        calls.append(1)
        return [_release()]

    monkeypatch.setattr(cu.CheckUpdate, "_get_release_info", staticmethod(fake_fetch))

    asyncio.run(cu.CheckUpdate.get_latest_info())
    asyncio.run(cu.CheckUpdate.get_latest_info(force=True))

    assert len(calls) == 2


def test_force_refresh_reports_release_fetch_failure(monkeypatch):
    cu = _check_update()
    monkeypatch.setattr(
        cu.CheckUpdate,
        "_get_release_info",
        staticmethod(lambda: _async_return([_release()])),
    )
    asyncio.run(cu.CheckUpdate.get_latest_info())

    async def boom():
        raise RuntimeError("network unavailable")

    monkeypatch.setattr(cu.CheckUpdate, "_get_release_info", staticmethod(boom))

    assert asyncio.run(cu.CheckUpdate.get_latest_info(force=True)) is None


def test_cache_expires(monkeypatch):
    cu = _check_update()
    calls = []

    async def fake_fetch():
        calls.append(1)
        return [_release()]

    monkeypatch.setattr(cu.CheckUpdate, "_get_release_info", staticmethod(fake_fetch))
    asyncio.run(cu.CheckUpdate.get_latest_info())

    # 把缓存时间往前拨到过期
    cu.CheckUpdate._cached_at = time.time() - cu.CACHE_TTL - 1
    asyncio.run(cu.CheckUpdate.get_latest_info())

    assert len(calls) == 2


def test_failure_keeps_previous_result(monkeypatch):
    """网络抖动不该让页首提示突然消失。"""
    cu = _check_update()
    monkeypatch.setattr(
        cu.CheckUpdate,
        "_get_release_info",
        staticmethod(lambda: _async_return([_release()])),
    )
    first = asyncio.run(cu.CheckUpdate.get_latest_info())

    async def boom():
        raise RuntimeError("网络不通")

    monkeypatch.setattr(cu.CheckUpdate, "_get_release_info", staticmethod(boom))
    cu.CheckUpdate._cached_at = 0  # 强制过期
    second = asyncio.run(cu.CheckUpdate.get_latest_info())

    assert first is not None
    assert second is not None
    assert second.version == first.version


async def _async_return(value):
    return value


def test_latest_commit_is_cached(monkeypatch):
    cu = _check_update()
    from ATRI.utils import git

    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        return git.GitResult(
            ok=True,
            stdout="abc123\trefs/heads/dev\n",
            stderr="",
        )

    monkeypatch.setattr(git, "run_git", fake_git)

    first = asyncio.run(cu.CheckUpdate.get_latest_commit("dev"))
    second = asyncio.run(cu.CheckUpdate.get_latest_commit("dev"))

    assert first == second == "abc123"
    assert calls == [("ls-remote", "origin", "refs/heads/dev")]


def test_latest_commit_failure_reports_none(monkeypatch):
    cu = _check_update()
    from ATRI.utils import git

    async def fake_git(*args, cwd=None):
        return git.GitResult(ok=False, stdout="", stderr="network unavailable")

    monkeypatch.setattr(git, "run_git", fake_git)

    assert asyncio.run(cu.CheckUpdate.get_latest_commit("dev")) is None


def test_force_latest_commit_failure_does_not_use_stale_cache(monkeypatch):
    cu = _check_update()
    from ATRI.utils import git

    calls = []

    async def fake_git(*args, cwd=None):
        calls.append(args)
        if len(calls) == 1:
            return git.GitResult(
                ok=True,
                stdout="abc123\trefs/heads/dev\n",
                stderr="",
            )
        return git.GitResult(ok=False, stdout="", stderr="network unavailable")

    monkeypatch.setattr(git, "run_git", fake_git)
    assert asyncio.run(cu.CheckUpdate.get_latest_commit("dev")) == "abc123"

    assert asyncio.run(cu.CheckUpdate.get_latest_commit("dev", force=True)) is None


# --------------------------------------------------- get_version_info


def test_version_info_reports_current(monkeypatch):
    from ATRI import __sub_version__, __version__

    cu = _check_update()
    monkeypatch.setattr(
        cu.CheckUpdate,
        "_get_release_info",
        staticmethod(lambda: _async_return([_release()])),
    )

    info = asyncio.run(_data_source().get_version_info())

    assert info.current == f"{__version__} {__sub_version__}"
    assert info.current_name


def test_version_info_detects_update(monkeypatch):
    cu = _check_update()
    monkeypatch.setattr(
        cu.CheckUpdate,
        "_get_release_info",
        staticmethod(lambda: _async_return([_release("YHN-LK0-099 Patch9")])),
    )

    info = asyncio.run(_data_source().get_version_info())

    assert info.has_update is True
    assert info.latest == "YHN-LK0-099 Patch9"
    assert info.notes


def test_version_info_no_update_when_same(monkeypatch):
    from ATRI import __sub_version__, __version__

    cu = _check_update()
    same = _release(f"{__version__} {__sub_version__}")
    monkeypatch.setattr(
        cu.CheckUpdate,
        "_get_release_info",
        staticmethod(lambda: _async_return([same])),
    )

    info = asyncio.run(_data_source().get_version_info())

    assert info.has_update is False


def test_version_info_reports_error_when_unreachable(monkeypatch):
    cu = _check_update()

    async def boom():
        raise RuntimeError("网络不通")

    monkeypatch.setattr(cu.CheckUpdate, "_get_release_info", staticmethod(boom))

    info = asyncio.run(_data_source().get_version_info())

    assert info.error
    assert info.has_update is False


def test_version_info_detects_dev_commit(monkeypatch):
    from ATRI.system.update import data_source as update_ds
    from ATRI.utils import git

    monkeypatch.setattr(update_ds, "current_branch_setting", lambda: "dev")
    force_values = []

    async def fake_latest_commit(branch, force=False):
        force_values.append(force)
        return "newcommit123"

    monkeypatch.setattr(
        update_ds.CheckUpdate,
        "get_latest_commit",
        staticmethod(fake_latest_commit),
    )
    monkeypatch.setattr(
        git, "head_commit", lambda cwd=None: _async_return("oldcommit456")
    )

    info = asyncio.run(_data_source().get_version_info(force=True))

    assert info.latest == "dev@newcomm"
    assert info.has_update is True
    assert info.notes
    assert "dev" in info.notes
    assert force_values == [True]


def test_version_info_reports_dev_commit_in_sync(monkeypatch):
    from ATRI.system.update import data_source as update_ds
    from ATRI.utils import git

    monkeypatch.setattr(update_ds, "current_branch_setting", lambda: "dev")
    monkeypatch.setattr(
        update_ds.CheckUpdate,
        "get_latest_commit",
        staticmethod(lambda branch, force=False: _async_return("samecommit123")),
    )
    monkeypatch.setattr(
        git, "head_commit", lambda cwd=None: _async_return("samecommit123")
    )

    info = asyncio.run(_data_source().get_version_info())

    assert info.latest == "dev@samecom"
    assert info.has_update is False


def test_version_info_force_refreshes_release(monkeypatch):
    from ATRI.system.update import data_source as update_ds

    monkeypatch.setattr(update_ds, "current_branch_setting", lambda: "main")
    force_values = []

    async def fake_latest_info(force=False):
        force_values.append(force)
        return type(
            "Release",
            (),
            {
                "version": "YHN-LK0-099 Patch9",
                "update_time": None,
                "info": "测试更新说明",
            },
        )()

    monkeypatch.setattr(
        update_ds.CheckUpdate, "get_latest_info", staticmethod(fake_latest_info)
    )

    asyncio.run(update_ds.Updater.get_version_info(force=True))

    assert force_values == [True]


# ------------------------------------------------------------- 路由


def test_version_route_registered():
    from ATRI.system.webapi.api.tabs.main import router

    paths = {getattr(r, "path", "") for r in router.routes}

    assert "/main/get_version_info" in paths


def test_update_route_registered():
    from ATRI.system.webapi.api.configure import router

    paths = {getattr(r, "path", "") for r in router.routes}

    assert "/configure/update" in paths


def test_update_route_requires_auth():
    """更新是敏感操作，必须带鉴权依赖。"""
    from ATRI.system.webapi.api.configure import router

    route = next(
        r for r in router.routes if getattr(r, "path", "") == "/configure/update"
    )

    assert route.dependencies, "缺少鉴权依赖"
