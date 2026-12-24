from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ATRI.command_manager import command_registry
from ATRI.configs.plugin_config import PluginConfig
from ATRI.exceptions import str_traceback
from ATRI.log import log
from ATRI.service import ServiceTools
from ATRI.utils.package_manager import PackageManager

from ....base_model import Result, normalize_page, paginate
from ....security import authentication
from .data_source import ApiDataSource
from .model import (
    CommandTarget,
    InstallDependenciesPayload,
    PluginCount,
    PluginDetail,
    PluginInfo,
    PluginLogLevel,
    PluginSwitch,
    PluginTypeList,
    ReloadPluginConfig,
    UpdateCommand,
    UpdatePlugin,
    UpdatePluginMeta,
)

router = APIRouter(prefix="/plugin")


@router.get(
    "/get_plugin_list",
    dependencies=[authentication()],
    response_model=Result[list[PluginInfo] | dict],
    response_class=JSONResponse,
    description="获取插件列表（可选 index/size 分页）",
)
async def _(
    plugin_type: list = Query(None),
    index: int | None = None,
    size: int | None = None,
) -> Result[list[PluginInfo] | dict]:
    try:
        normalize_page(index, size)
        result = await ApiDataSource.get_plugin_list(plugin_type)
        return Result.ok(paginate(result, index, size), "拿到信息啦!")
    except ValueError as e:
        return Result.fail(str(e), 400)
    except Exception as e:
        log.error(f"{router.prefix}/get_plugin_list 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_plugin_count",
    dependencies=[authentication()],
    response_model=Result[PluginCount],
    response_class=JSONResponse,
    description="获取插件数量",
)
async def _() -> Result[PluginCount]:
    try:
        plugin_count = await ApiDataSource.get_plugin_count()
        return Result.ok(plugin_count, "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_plugin_count 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_plugin_types",
    dependencies=[authentication()],
    response_model=Result[PluginTypeList],
    response_class=JSONResponse,
    description="获取插件类型列表",
)
async def _() -> Result[PluginTypeList]:
    try:
        plugin_types = await ApiDataSource.get_plugin_types()
        return Result.ok(plugin_types, "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_plugin_types 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.post(
    "/update_plugin",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="更新插件参数",
)
async def _(param: UpdatePlugin) -> Result:
    try:
        await ApiDataSource.update_plugin(param)
        return Result.ok(info="已经帮你写好啦!")
    except (ValueError, KeyError):
        return Result.fail("插件数据不存在...")
    except Exception as e:
        log.error(f"{router.prefix}/update_plugin 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/update_plugin_meta",
    dependencies=[authentication()],
    response_model=Result[PluginDetail],
    response_class=JSONResponse,
    description="编辑插件元数据与版本",
)
async def _(param: UpdatePluginMeta) -> Result[PluginDetail]:
    try:
        values = param.model_dump(exclude={"service"}, exclude_none=True)
        ApiDataSource.update_plugin_meta(param.service, values)
        detail = await ApiDataSource.get_plugin_detail(param.service)
        return Result.ok(detail, "已经帮你改好啦!")
    except ValueError as e:
        return Result.fail(str(e))
    except Exception as e:
        log.error(f"{router.prefix}/update_plugin_meta 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/change_switch",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="开关插件",
)
async def _(param: PluginSwitch) -> Result:
    try:
        s = ServiceTools(param.service)
        config = s.load_service_config()
        config.enabled = param.status
        s.save_service_config(config)
        return Result.ok(info="成功改变了开关状态!")
    except Exception as e:
        log.error(f"{router.prefix}/change_switch 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.get(
    "/get_plugin",
    dependencies=[authentication()],
    response_model=Result[PluginDetail],
    response_class=JSONResponse,
    description="获取插件详情",
)
async def _(service: str) -> Result[PluginDetail]:
    try:
        detail = await ApiDataSource.get_plugin_detail(service)
        return Result.ok(detail, "获取成功!")
    except (ValueError, KeyError):
        return Result.fail("插件数据不存在...")
    except Exception as e:
        log.error(f"{router.prefix}/get_plugin 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/install_dependencies",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="安装/卸载依赖",
)
async def _(payload: InstallDependenciesPayload) -> Result:
    try:
        if not payload.dependencies:
            return Result.fail("依赖列表不能为空")
        if payload.handle_type == "install":
            _, result = PackageManager().install(payload.dependencies)
        else:
            _, result = PackageManager().uninstall(payload.dependencies)
        return Result.ok(result)
    except Exception as e:
        log.error(f"{router.prefix}/install_dependencies 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_load_report",
    dependencies=[authentication()],
    response_model=Result[list[dict[str, Any]]],
    response_class=JSONResponse,
    description="获取本次启动的插件加载结果（含失败原因）",
)
async def _() -> Result[list[dict[str, Any]]]:
    try:
        from ATRI.load import plugin_load_report

        return Result.ok(plugin_load_report(), "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_load_report 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/set_plugin_log_level",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="设置插件日志级别（level 为空恢复默认）",
)
async def _(param: PluginLogLevel) -> Result[dict[str, Any]]:
    try:
        from ATRI.log import get_plugin_level, set_plugin_level

        previous = set_plugin_level(param.plugin, param.level)
        return Result.ok(
            {
                "plugin": param.plugin,
                "level": get_plugin_level(param.plugin),
                "previous": previous,
            }
        )
    except ValueError as e:
        return Result.fail(str(e))
    except Exception as e:
        log.error(f"{router.prefix}/set_plugin_log_level 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/reload_plugin_config",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="重新从磁盘加载插件配置（外部改文件后无需重启）",
)
async def _(param: ReloadPluginConfig) -> Result[dict[str, Any]]:
    try:
        if param.service == "LK插件":
            p_c = PluginConfig.get_config("LK插件")
        else:
            if param.service not in ServiceTools.service_list:
                raise ValueError("插件不存在")
            p_c = ServiceTools.service_list[param.service].plugin_config()
        if p_c is None:
            return Result.fail("插件配置不存在")
        p_c.reload()
        return Result.ok(p_c.describe(), "已重新加载!")
    except (ValueError, KeyError):
        return Result.fail("插件数据不存在...")
    except Exception as e:
        log.error(f"{router.prefix}/reload_plugin_config 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.get(
    "/get_commands",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="列出命令、开关、别名与冲突",
)
async def _() -> Result[dict[str, Any]]:
    try:
        return Result.ok(
            {
                "commands": command_registry.describe(),
                "conflicts": command_registry.conflicts(),
            },
            "拿到信息啦!",
        )
    except Exception as e:
        log.error(f"{router.prefix}/get_commands 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


def _command_payload(service: str, command: str) -> dict[str, Any]:
    entry = command_registry.get(service, command)
    if entry is None:
        raise ValueError(f"命令不存在：{service}:{command}")
    return {
        "service": entry.service,
        "command": entry.command,
        "enabled": entry.enabled,
        "aliases": list(entry.aliases),
        "default_aliases": list(entry.default_aliases),
    }


@router.post(
    "/update_command",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="修改单条命令的开关或别名",
)
async def _(param: UpdateCommand) -> Result[dict[str, Any]]:
    try:
        if param.enabled is None and param.aliases is None:
            raise ValueError("enabled 与 aliases 至少提供一个")
        if param.enabled is not None:
            command_registry.set_enabled(param.service, param.command, param.enabled)
        if param.aliases is not None:
            command_registry.set_aliases(param.service, param.command, param.aliases)
        return Result.ok(
            {
                "command": _command_payload(param.service, param.command),
                "conflicts": command_registry.conflicts(),
            },
            "已经帮你改好啦!",
        )
    except ValueError as e:
        return Result.fail(str(e))
    except Exception as e:
        log.error(f"{router.prefix}/update_command 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/reset_command",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="恢复命令的默认开关与别名",
)
async def _(param: CommandTarget) -> Result[dict[str, Any]]:
    try:
        command_registry.reset(param.service, param.command)
        return Result.ok(
            {"command": _command_payload(param.service, param.command)},
            "已经恢复默认啦!",
        )
    except ValueError as e:
        return Result.fail(str(e))
    except Exception as e:
        log.error(f"{router.prefix}/reset_command 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/reload_commands",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="重新读取 commands.json 并应用变更",
)
async def _() -> Result[dict[str, Any]]:
    try:
        command_registry.reload()
        return Result.ok(
            {
                "commands": command_registry.describe(),
                "conflicts": command_registry.conflicts(),
            },
            "已重新加载!",
        )
    except Exception as e:
        log.error(f"{router.prefix}/reload_commands 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.get(
    "/get_plugin_config",
    dependencies=[authentication()],
    response_model=Result[dict[str, Any]],
    response_class=JSONResponse,
    description="获取插件详情",
)
async def _(service: str) -> Result[dict[str, Any]]:
    try:
        if service == "agent":
            return Result.fail("agent 插件请使用专用配置页面")
        if service == "LK插件":
            detail = PluginConfig.get_config("LK插件")
            if detail is None:
                return Result.fail("插件配置不存在")
            return Result.ok(detail.describe(), "获取成功!")
        if service not in ServiceTools.service_list:
            raise ValueError("插件不存在")
        s = ServiceTools.service_list[service]
        p_c = s.plugin_config()
        if p_c is None:
            return Result.fail("插件配置不存在")
        detail = p_c.describe()
        return Result.ok(detail, "获取成功!")
    except (ValueError, KeyError):
        return Result.fail("插件数据不存在...")
    except Exception as e:
        log.error(f"{router.prefix}/get_plugin 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")


@router.post(
    "/update_plugin_config",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="更新插件参数",
)
async def _(param: UpdatePlugin) -> Result:
    try:
        if param.service == "LK插件":
            p_c = PluginConfig.get_config("LK插件")
            if p_c is None:
                return Result.fail("插件配置不存在")
            if param.configs is None:
                raise ValueError("插件配置不能为空")
            p_c.update(param.configs)
            return Result.ok(info="已经帮你写好啦!")
        if param.service not in ServiceTools.service_list:
            raise ValueError("插件不存在")
        s = ServiceTools.service_list[param.service]
        p_c = s.plugin_config()
        if p_c is None:
            return Result.fail("插件配置不存在")
        if param.configs is None:
            raise ValueError("插件配置不能为空")
        p_c.update(param.configs)
        return Result.ok(info="已经帮你写好啦!")
    except (ValueError, KeyError):
        return Result.fail("插件数据不存在...")
    except Exception as e:
        log.error(f"{router.prefix}/update_plugin 调用错误:{str_traceback(e)}")
        return Result.fail(f"{type(e)}: {e}")
