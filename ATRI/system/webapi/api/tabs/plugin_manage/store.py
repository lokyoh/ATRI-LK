from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ATRI import tasks as task_manager
from ATRI.exceptions import str_traceback
from ATRI.log import log
from ATRI.service import ServiceTools
from ATRI.system.plugin_store import progress
from ATRI.system.plugin_store.data_source import PluginManager
from ATRI.version import compat_range, framework_version

from ....base_model import Result
from ....security import authentication
from ...tasks import TaskSubmitted
from .model import PluginRequest

router = APIRouter(prefix="/store")


@router.post(
    "/refresh_plugin_store",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="强制从商店索引刷新插件列表",
)
async def _() -> Result:
    try:
        plugin_list = await PluginManager.refresh_list()
        return Result.ok(info=f"已刷新，共 {len(plugin_list)} 个插件")
    except Exception as e:
        log.error(f"{router.prefix}/refresh_plugin_store 调用错误:{str_traceback(e)}")
        return Result.fail(f"刷新失败：{type(e).__name__}: {e}")


@router.get(
    "/get_store_progress",
    dependencies=[authentication()],
    response_model=Result[list],
    response_class=JSONResponse,
    description="获取插件安装/更新进度",
)
async def _() -> Result[list]:
    try:
        return Result.ok(progress.snapshot(), "拿到进度啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_store_progress 调用错误:{str_traceback(e)}")
        return Result.fail(f"获取进度失败：{type(e).__name__}: {e}")


@router.get(
    "/get_plugin_store",
    dependencies=[authentication()],
    response_model=Result[dict],
    response_class=JSONResponse,
    description="获取插件商店插件信息",
)
async def _() -> Result[dict]:
    try:
        # 获取插件列表
        plugin_data = await PluginManager.get_plugin_list()
        # 获取已安装的模块列表
        plugins = list(ServiceTools.service_list.keys())
        # 适配版本以仓库远端 meta.yml 为准，本地 meta.yml 只作兜底
        entries = await PluginManager.get_entries(list(plugin_data))
        # 转换插件数据格式
        plugin_list = []
        for idx, entry in enumerate(entries):
            plugin_name = entry.name
            p_version = entry.version
            if p_version == "github":
                p_version = "unknown"
            # 列表只读上次检查的结果，联网检查在 /store/check_updates
            update_versions = PluginManager.cached_update_state(plugin_name)
            local_version = None
            remote_version = None
            if update_versions is not None:
                local_version, remote_version = update_versions
            compat = PluginManager.compat(entry)
            requirement = entry.requirement
            plugin_list.append(
                {
                    "id": idx,
                    "name": plugin_name,
                    "author": entry.author or "未知",
                    "version": p_version,
                    "plugin_type": requirement.type,
                    "description": entry.docs,
                    "short_desc": entry.short_desc,
                    "icon": entry.icon,
                    "links": entry.links,
                    "platforms": entry.platforms,
                    "github_url": entry.repo,
                    "need_update": update_versions is not None,
                    "local_version": local_version,
                    "remote_version": remote_version,
                    "require_framework": requirement.framework,
                    "framework_version": compat.framework,
                    "supported_framework": compat.supported,
                    "compatible": compat.ok,
                    "compat_status": compat.status,
                    "compat_label": compat.label,
                    "compat_reason": compat.reason,
                }
            )
        return Result.ok(
            {
                "install_plugin": plugins,
                "plugin_list": plugin_list,
                "framework_version": framework_version(),
                "supported_framework": compat_range(),
            }
        )
    except Exception as e:
        str_tb = str_traceback(e)
        log.error(f"获取插件商店插件信息失败:{str_tb}")
        return Result.fail(f"获取插件商店插件信息失败：{type(e).__name__}: {e}")


@router.post(
    "/check_updates",
    dependencies=[authentication()],
    response_model=Result[dict],
    response_class=JSONResponse,
    description="批量检查已装插件是否有更新",
)
async def _() -> Result[dict]:
    try:
        result = await PluginManager.check_updates()
        return Result.ok(result, "检查完成")
    except Exception as e:
        log.error(f"{router.prefix}/check_updates 调用错误:{str_traceback(e)}")
        return Result.fail(f"检查更新失败：{type(e).__name__}: {e}")


@router.post(
    "/install_plugin",
    dependencies=[authentication()],
    response_model=Result[TaskSubmitted],
    response_class=JSONResponse,
    description="提交安装插件任务（202 + 任务号，进度查 /tasks/{id}）",
    status_code=202,
)
async def _(request: PluginRequest) -> Result[TaskSubmitted]:
    try:
        plugin_name = request.service
        force = bool(request.force)

        async def factory(task_id: str) -> dict:
            await PluginManager.install_plugin(
                plugin_name, load=True, force=force, task_id=task_id
            )
            return {"service": plugin_name, "message": f"插件 {plugin_name} 安装成功"}

        record = task_manager.submit(
            "store.install", f"安装插件 {plugin_name}", factory
        )
        return Result.ok(
            TaskSubmitted(
                task_id=record.id,
                kind=record.kind,
                title=record.title,
                status=record.status,
            ),
            f"插件 {plugin_name} 安装任务已提交",
            202,
        )
    except Exception as e:
        str_tb = str_traceback(e)
        log.error(f"安装插件失败:{str_tb}")
        return Result.fail(f"安装插件任务提交失败：{type(e).__name__}: {e}")


@router.post(
    "/update_plugin",
    dependencies=[authentication()],
    response_model=Result[TaskSubmitted],
    response_class=JSONResponse,
    description="提交更新插件任务（202 + 任务号，进度查 /tasks/{id}）",
    status_code=202,
)
async def _(request: PluginRequest) -> Result[TaskSubmitted]:
    try:
        plugin_name = request.service
        force = bool(request.force)

        async def factory(task_id: str) -> dict:
            ok, msg = await PluginManager.update_plugin(
                plugin_name, force=force, task_id=task_id
            )
            if not ok:
                raise RuntimeError(msg)
            return {"service": plugin_name, "message": msg}

        record = task_manager.submit("store.update", f"更新插件 {plugin_name}", factory)
        return Result.ok(
            TaskSubmitted(
                task_id=record.id,
                kind=record.kind,
                title=record.title,
                status=record.status,
            ),
            f"插件 {plugin_name} 更新任务已提交",
            202,
        )
    except Exception as e:
        str_tb = str_traceback(e)
        log.error(f"更新插件失败:{str_tb}")
        return Result.fail(f"更新插件任务提交失败：{type(e).__name__}: {e}")


@router.post(
    "/remove_plugin",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="移除插件",
)
async def _(request: PluginRequest) -> Result:
    try:
        await PluginManager.remove_plugin(request.service)
        return Result.ok(info=f"插件 {request.service} 移除成功")
    except Exception as e:
        str_tb = str_traceback(e)
        log.error(f"移除插件失败:{str_tb}")
        return Result.fail(f"移除插件失败：{type(e).__name__}: {e}")
