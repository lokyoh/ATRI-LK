"""J15：WebUI 启动探测、原子更新与版本持久化。"""

import asyncio
import zipfile

import pytest


def _public():
    from ATRI.system.webapi import public

    return public


def _configure(tmp_path, monkeypatch):
    public = _public()
    webui = tmp_path / "webui"
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(public, "WEBUI_PATH", webui)
    monkeypatch.setattr(public, "VERSION_FILE", webui / "version")
    monkeypatch.setattr(public, "TEMP_DIR", temp)
    monkeypatch.setattr(public, "_latest_version_cache", None)
    return public, webui, temp


def _make_zip(path, files: dict[str, str]):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)


def _zip_bytes(tmp_path, files: dict[str, str]) -> bytes:
    archive = tmp_path / "fixture.zip"
    _make_zip(archive, files)
    return archive.read_bytes()


class _Response:
    def __init__(self, content: bytes = b"", json_data=None, fail: bool = False):
        self.content = content
        self._json = json_data
        self.fail = fail
        self.raise_called = False

    def raise_for_status(self):
        self.raise_called = True
        if self.fail:
            raise RuntimeError("http 500")

    def json(self):
        return self._json


def _old_webui(webui):
    webui.mkdir(parents=True)
    (webui / "index.html").write_text("old-index", encoding="utf-8")
    (webui / "assets").mkdir()
    (webui / "assets" / "old.js").write_text("old-js", encoding="utf-8")
    (webui / "menu.json").write_text('{"menu": "keep"}', encoding="utf-8")
    (webui / "token.json").write_text('{"token": "keep"}', encoding="utf-8")
    (webui / "version").write_text("1.0.0", encoding="utf-8")


def test_webui_download_swaps_atomically_and_preserves_user_files(
    tmp_path, monkeypatch
):
    public, webui, _ = _configure(tmp_path, monkeypatch)
    _old_webui(webui)
    archive = _zip_bytes(
        tmp_path,
        {
            "index.html": "new-index",
            "assets/app.js": "new-js",
        },
    )
    calls = []

    async def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return _Response(content=archive)

    monkeypatch.setattr(public.request, "get", fake_get)

    asyncio.run(public.webui_download("1.1.0"))

    assert calls[0][1]["timeout"] == public.REQUEST_TIMEOUT
    assert (webui / "index.html").read_text(encoding="utf-8") == "new-index"
    assert (webui / "assets" / "app.js").read_text(encoding="utf-8") == "new-js"
    assert not (webui / "assets" / "old.js").exists()
    assert (webui / "menu.json").read_text(encoding="utf-8") == '{"menu": "keep"}'
    assert (webui / "token.json").read_text(encoding="utf-8") == '{"token": "keep"}'
    assert (webui / "version").read_text(encoding="utf-8") == "1.1.0"
    backup = public._webui_backup_path()
    assert backup.is_dir()
    assert (backup / "index.html").read_text(encoding="utf-8") == "old-index"
    assert not public._webui_staging_path().exists()

    # 下一次启动成功：清掉上一版备份，保留新版本
    public._recover_webui_swap()
    assert not backup.exists()
    assert (webui / "index.html").read_text(encoding="utf-8") == "new-index"


def test_webui_download_bad_archive_keeps_old_version(tmp_path, monkeypatch):
    public, webui, _ = _configure(tmp_path, monkeypatch)
    _old_webui(webui)

    async def fake_get(url, **kwargs):
        return _Response(content=b"not a zip")

    monkeypatch.setattr(public.request, "get", fake_get)

    with pytest.raises(RuntimeError, match="压缩包无效"):
        asyncio.run(public.webui_download("2.0.0"))

    assert (webui / "index.html").read_text(encoding="utf-8") == "old-index"
    assert (webui / "version").read_text(encoding="utf-8") == "1.0.0"
    assert not public._webui_staging_path().exists()


def test_background_download_stages_until_next_startup(tmp_path, monkeypatch):
    public, webui, _ = _configure(tmp_path, monkeypatch)
    _old_webui(webui)
    archive = _zip_bytes(
        tmp_path,
        {"index.html": "staged-index", "assets/app.js": "staged-js"},
    )

    async def fake_get(url, **kwargs):
        return _Response(content=archive)

    monkeypatch.setattr(public.request, "get", fake_get)

    asyncio.run(public._download_webui_staging("3.0.0"))

    staging = public._webui_staging_path()
    assert staging.is_dir()
    assert (webui / "index.html").read_text(encoding="utf-8") == "old-index"
    assert (staging / "version").read_text(encoding="utf-8") == "3.0.0"
    assert (staging / "menu.json").read_text(encoding="utf-8") == '{"menu": "keep"}'

    public._recover_webui_swap()
    assert not staging.exists()
    assert (webui / "index.html").read_text(encoding="utf-8") == "staged-index"
    assert (webui / "version").read_text(encoding="utf-8") == "3.0.0"
    assert public._webui_backup_path().is_dir()


def test_recover_interrupted_two_renames_restores_old(tmp_path, monkeypatch):
    public, webui, _ = _configure(tmp_path, monkeypatch)
    backup = public._webui_backup_path()
    backup.mkdir(parents=True)
    (backup / "index.html").write_text("old-index", encoding="utf-8")

    public._recover_webui_swap()

    assert not backup.exists()
    assert (webui / "index.html").read_text(encoding="utf-8") == "old-index"


def test_latest_webui_version_cached_and_timeout(tmp_path, monkeypatch):
    public, _webui, _ = _configure(tmp_path, monkeypatch)
    calls = []
    fail = {"value": False}

    async def fake_get(url, **kwargs):
        calls.append(kwargs)
        if fail["value"]:
            return _Response(fail=True)
        return _Response(json_data=[{"tag_name": "v4.0.0"}])

    monkeypatch.setattr(public.request, "get", fake_get)

    assert asyncio.run(public.get_latest_webui_version()) == "v4.0.0"
    assert calls[0]["timeout"] == public.REQUEST_TIMEOUT
    assert asyncio.run(public.get_latest_webui_version()) == "v4.0.0"
    assert len(calls) == 1
    assert asyncio.run(public.get_latest_webui_version(force=True)) == "v4.0.0"
    assert len(calls) == 2

    fail["value"] = True
    assert asyncio.run(public.get_latest_webui_version(force=True)) == "error"
    assert len(calls) == 3
    # 失败不覆盖已有成功缓存：TTL 内仍可直接用旧结果
    fail["value"] = False
    assert asyncio.run(public.get_latest_webui_version()) == "v4.0.0"
    assert len(calls) == 3


def test_latest_webui_version_failure_not_cached(tmp_path, monkeypatch):
    public, _webui, _ = _configure(tmp_path, monkeypatch)
    fail = {"value": True}
    calls = []

    async def fake_get(url, **kwargs):
        calls.append(1)
        if fail["value"]:
            return _Response(fail=True)
        return _Response(json_data=[{"tag_name": "v5.0.0"}])

    monkeypatch.setattr(public.request, "get", fake_get)

    assert asyncio.run(public.get_latest_webui_version()) == "error"
    fail["value"] = False
    # 失败结果不写缓存，恢复后立即请求网络并拿到版本
    assert asyncio.run(public.get_latest_webui_version()) == "v5.0.0"
    assert len(calls) == 2


def test_background_update_only_stages_when_already_downloaded(tmp_path, monkeypatch):
    public, webui, _ = _configure(tmp_path, monkeypatch)
    _old_webui(webui)
    archive = _zip_bytes(
        tmp_path,
        {"index.html": "bg-index", "assets/app.js": "bg-js"},
    )

    async def fake_get(url, **kwargs):
        if url == public.REPO_RELEASE_URL:
            return _Response(json_data=[{"tag_name": "9.0.0"}])
        return _Response(content=archive)

    monkeypatch.setattr(public.request, "get", fake_get)
    asyncio.run(public._check_webui_update_background())

    # 静态目录可能已挂载，后台只落 staging，不直接替换 WEBUI_PATH
    assert (webui / "index.html").read_text(encoding="utf-8") == "old-index"
    staging = public._webui_staging_path()
    assert (staging / "index.html").read_text(encoding="utf-8") == "bg-index"
    assert (staging / "version").read_text(encoding="utf-8") == "9.0.0"


def test_static_cache_headers(tmp_path, monkeypatch):
    public, webui, _ = _configure(tmp_path, monkeypatch)
    (webui / "assets").mkdir(parents=True)
    (webui / "assets" / "app.js").write_text("js", encoding="utf-8")
    (webui / "index.html").write_text("html", encoding="utf-8")

    index = asyncio.run(public.index())
    assert index.headers["Cache-Control"] == public._CACHE_NO_CACHE
    assert "max-age=" in asyncio.run(public.favicon()).headers["Cache-Control"]
    fallback = asyncio.run(public.spa_fallback("dashboard"))
    assert fallback.headers["Cache-Control"] == public._CACHE_NO_CACHE

    static = public.CachedStaticFiles(
        directory=webui / "assets", cache_control=public._CACHE_IMMUTABLE
    )
    scope = {
        "type": "http",
        "method": "GET",
        "headers": [],
        "path": "/assets/app.js",
    }
    response = asyncio.run(static.get_response("app.js", scope))
    assert response.headers["Cache-Control"] == public._CACHE_IMMUTABLE
