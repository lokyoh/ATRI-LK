import asyncio
import os
import shutil
import time
import zipfile
from pathlib import Path

import anyio
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ATRI.dir import DATA_DIR, TEMP_DIR
from ATRI.exceptions import str_traceback
from ATRI.log import log
from ATRI.utils import request

router = APIRouter()
WEBUI_PATH = DATA_DIR / "webui"
VERSION_FILE = WEBUI_PATH / "version"
REPO_RELEASE_URL = "https://api.github.com/repos/lokyoh/ATRI-LK-WebUI/releases"
WEBUI_URL = (
    "https://github.com/lokyoh/ATRI-LK-WebUI/releases/latest/download/public.zip"
)
# WebUI 目录下由程序生成的用户数据, 更新时需保留
WEBUI_USER_FILES = {"menu.json", "token.json"}

REQUEST_TIMEOUT = 15
"""启动与后台更新检查的网络超时（秒），避免离线时把启动卡在默认长超时上。"""

VERSION_CACHE_TTL = 6 * 3600
"""远程 WebUI 版本检查结果缓存秒数（D1：每次启动都打 GitHub API 会撞限流）。"""

_CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
_CACHE_NO_CACHE = "no-cache"

_latest_version_cache: tuple[float, str] | None = None


def _webui_staging_path() -> Path:
    return WEBUI_PATH.with_name(f".{WEBUI_PATH.name}.staging")


def _webui_backup_path() -> Path:
    return WEBUI_PATH.with_name(f".{WEBUI_PATH.name}.old")


class CachedStaticFiles(StaticFiles):
    """给 StaticFiles 响应统一补 Cache-Control 头（E2）。"""

    def __init__(self, *args, cache_control: str = _CACHE_NO_CACHE, **kwargs):
        self.cache_control = cache_control
        super().__init__(*args, **kwargs)

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", self.cache_control)
        return response


@router.get("/")
async def index():
    return FileResponse(
        WEBUI_PATH / "index.html",
        headers={"Cache-Control": _CACHE_NO_CACHE},
    )


@router.get("/favicon.ico")
async def favicon():
    return FileResponse(
        WEBUI_PATH / "favicon.ico",
        headers={"Cache-Control": "public, max-age=86400"},
    )


# 放在最后: 兜底路由会匹配所有剩余路径, 先注册的具体路由会被它拦截
@router.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str):
    if full_path.startswith(("atri/", "api/", "assets/")):
        raise HTTPException(status_code=404, detail="Not Found")
    if "." in full_path.split("/")[-1]:
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(
        WEBUI_PATH / "index.html",
        headers={"Cache-Control": _CACHE_NO_CACHE},
    )


def check_webui_exists():
    return (WEBUI_PATH / "index.html").exists()


def clean_webui_files():
    """清理 WebUI 旧文件, 保留用户数据(menu.json/token.json)

    旧版本打包出的 assets 文件名带哈希, 不清理会一直堆积无用文件。
    """
    if not WEBUI_PATH.exists():
        return
    for item in WEBUI_PATH.iterdir():
        if item.name in WEBUI_USER_FILES:
            log.debug(f"保留用户数据: {item.name}")
            continue
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)
    log.info("已清理WebUI旧文件")


def _activate_webui_staging() -> None:
    """在 ``init_public`` 挂载静态目录之前，把暂存目录原子替换为正式目录。"""
    staging = _webui_staging_path()
    backup = _webui_backup_path()
    if not staging.exists():
        return
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    if WEBUI_PATH.exists():
        os.replace(WEBUI_PATH, backup)
    try:
        os.replace(staging, WEBUI_PATH)
    except OSError:
        if backup.exists() and not WEBUI_PATH.exists():
            os.replace(backup, WEBUI_PATH)
        raise


def _recover_webui_swap() -> None:
    """恢复中断的更新，并在挂载静态目录前应用已下载好的暂存版本。

    更新是「webui → webui.old、webui.staging → webui」两次同盘改名：
    若两次改名之间进程退出，本次启动先把旧目录换回来，保证旧版本可用；
    若新目录已就位，则清掉上一版备份（约定保留到下一次启动成功）。
    后台检查下载的新版本只落在 ``webui.staging``，到下一次启动、
    ``init_public`` 挂载之前才切换，避免 Windows 上静态目录被句柄占用。
    """
    staging = _webui_staging_path()
    backup = _webui_backup_path()
    try:
        if backup.exists():
            if not WEBUI_PATH.exists():
                log.warning("检测到上次 WebUI 更新中断，恢复旧版本...")
                os.replace(backup, WEBUI_PATH)
            else:
                shutil.rmtree(backup, ignore_errors=True)
        if staging.exists():
            if (staging / "index.html").is_file():
                log.info("检测到已下载的 WebUI 新版本，启动时切换...")
                _activate_webui_staging()
            else:
                shutil.rmtree(staging, ignore_errors=True)
    except OSError as e:
        log.warning(f"恢复 WebUI 更新残留失败: {e}")


def _read_version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


async def _write_version_file(version: str, target_dir: Path | None = None) -> None:
    if not version:
        return
    target_dir = target_dir or WEBUI_PATH
    target_dir.mkdir(parents=True, exist_ok=True)
    version_file = target_dir / VERSION_FILE.name
    tmp = version_file.with_name(f".{version_file.name}.tmp")
    try:
        async with await anyio.open_file(tmp, "w", encoding="utf-8") as f:
            await f.write(version)
        os.replace(tmp, version_file)
    except OSError as e:
        log.warning(f"写入 WebUI 版本文件失败: {e}")
        tmp.unlink(missing_ok=True)


async def _download_webui_staging(version: str | None = None) -> None:
    """下载并校验 WebUI，在 ``WEBUI_PATH`` 同级拼出完整的 staging 目录。"""
    log.info("开始下载WebUI...")
    zip_path = TEMP_DIR / "public.zip"
    unpack_path = TEMP_DIR / "webui_unpack"
    staging = _webui_staging_path()
    try:
        response = await request.get(
            WEBUI_URL, follow_redirects=True, timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        async with await anyio.open_file(zip_path, "wb") as f:
            await f.write(response.content)
        if not zipfile.is_zipfile(zip_path):
            raise RuntimeError("WebUI 压缩包无效")

        # 先解压到临时目录校验, 避免坏包直接覆盖 WEBUI_PATH
        shutil.rmtree(unpack_path, ignore_errors=True)
        log.info("解压WebUI...")
        shutil.unpack_archive(zip_path, unpack_path)
        if not (unpack_path / "index.html").is_file():
            raise RuntimeError("WebUI 压缩包缺少 index.html")
        if not (unpack_path / "assets").is_dir():
            raise RuntimeError("WebUI 压缩包缺少 assets/")

        # 在 WEBUI_PATH 同级目录拼出完整新版本（同盘 rename），
        # 旧目录到第二次改名成功前一直保留；用户数据以本地为准复制进去。
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        for item in unpack_path.iterdir():
            target = staging / item.name
            if item.is_dir():
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
        for name in WEBUI_USER_FILES:
            local_file = WEBUI_PATH / name
            if not local_file.is_file():
                continue
            target = staging / name
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            shutil.copy2(local_file, target)
            log.debug(f"保留用户数据: {name}")
        if version:
            await _write_version_file(version, staging)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(unpack_path, ignore_errors=True)
        zip_path.unlink(missing_ok=True)


async def webui_download(version: str | None = None):
    """启动前下载并立即切换 WebUI（无本地版本时或手动调用）。"""
    staging = _webui_staging_path()
    try:
        await _download_webui_staging(version)
        _activate_webui_staging()
        if version is None:
            version = await get_latest_webui_version()
        if version and version != "error":
            await _write_version_file(version)
        log.success("WebUI下载完成")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


async def get_latest_webui_version(force: bool = False) -> str:
    """取最新 WebUI 版本号；成功结果缓存 6 小时，失败不缓存。"""
    global _latest_version_cache
    now = time.time()
    if (
        not force
        and _latest_version_cache is not None
        and now - _latest_version_cache[0] < VERSION_CACHE_TTL
    ):
        return _latest_version_cache[1]
    try:
        response = await request.get(REPO_RELEASE_URL, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        latest_release = data[0]
        version = str(latest_release["tag_name"])
        _latest_version_cache = (now, version)
        return version
    except Exception as e:
        log.error(f"获取最新 WebUI 版本失败: {str_traceback(e)}")
        return "error"


async def _check_webui_update_background() -> None:
    """后台检查 WebUI 更新；离线或失败时保留本地版本，不阻塞启动。"""
    try:
        stored = _read_version()
        latest = await get_latest_webui_version()
        if latest == "error":
            return
        if stored != latest:
            log.info(f"WebUI 需要更新，当前: {stored or '未知'}，最新版本: {latest}")
            # 静态目录已挂载时不在后台直接替换（Windows 上可能被句柄占用），
            # 只下到 staging，下一次启动在挂载前由 _recover_webui_swap 切换。
            await _download_webui_staging(latest)
            log.success("WebUI 新版本已下载，将在下次启动时切换")
    except Exception as e:
        log.error(f"后台检查 WebUI 更新失败: {str_traceback(e)}")


async def init_public(app: FastAPI):
    try:
        _recover_webui_swap()
        if not check_webui_exists():
            await webui_download()
        else:
            version = _read_version()
            if version:
                log.info(f"WebUI 版本: {version}")
            else:
                log.warning("WebUI 版本文件不存在，将在后台检查更新。")
            # D1：本地 WebUI 离线优先，版本探测放后台任务，不阻塞启动
            task = asyncio.create_task(_check_webui_update_background())
            app.state.webui_update_task = task

        if not WEBUI_PATH.exists():
            return
        folders = [x.name for x in WEBUI_PATH.iterdir() if x.is_dir()]
        for pathname in folders:
            log.debug(f"挂载文件夹: {pathname}")
            cache_control = (
                _CACHE_IMMUTABLE if pathname == "assets" else _CACHE_NO_CACHE
            )
            app.mount(
                f"/{pathname}",
                CachedStaticFiles(
                    directory=WEBUI_PATH / pathname,
                    check_dir=True,
                    cache_control=cache_control,
                ),
                name=f"public_{pathname}",
            )
        app.include_router(router)
    except Exception as e:
        log.error(f"初始化 WebUI资源 失败:{str_traceback(e)}")
