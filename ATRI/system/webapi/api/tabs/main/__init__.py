import time
from collections.abc import Callable

import nonebot
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from nonebot.config import Config
from starlette.websockets import WebSocket

from ATRI.auth import ban as auth_ban
from ATRI.bot.status import BotStatus, GlobalStatus, Statu
from ATRI.bot.utils import BotUtils
from ATRI.exceptions import str_traceback
from ATRI.log import log
from ATRI.scheduler import SchedulerController
from ATRI.system.manage import BotManager

from ....base_model import Result, normalize_page, paginate
from ....config import QueryDateType
from ....security import authentication
from ....ws_publisher import serve_publisher
from .data_source import ApiDataSource
from .model import (
    ActiveGroup,
    BaseInfo,
    BotBlockModule,
    BotManageUpdateParam,
    BotStatusConfigParam,
    BotStatusParam,
    HotPlugin,
    NonebotData,
    QueryCount,
    VersionInfo,
)
from .status_broadcaster import STATUS_BROADCASTER

driver = nonebot.get_driver()
run_time = time.time()

ws_router = APIRouter()
router = APIRouter(prefix="/main")


@router.get(
    "/get_base_info",
    dependencies=[authentication()],
    response_model=Result[list[BaseInfo]],
    response_class=JSONResponse,
    description="基础信息",
)
async def _(bot_id: str | None = None) -> Result[list[BaseInfo]]:
    """获取Bot基础信息

    参数:
        bot_id (Optional[str], optional): bot_id. Defaults to None.

    返回:
        Result: 获取指定bot信息与bot列表
    """
    try:
        result = await ApiDataSource.get_base_info(bot_id)
        if not result:
            Result.warning_("无Bot连接...")
        return Result.ok(result, "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_base_info 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_version_info",
    dependencies=[authentication()],
    response_model=Result[VersionInfo],
    response_class=JSONResponse,
    description="获取版本信息与可更新版本",
)
async def _(force: bool = False) -> Result[VersionInfo]:
    try:
        info = await ApiDataSource.get_version_info(force=force)
        return Result.ok(info, "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_version_info 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_all_chat_count",
    dependencies=[authentication()],
    response_model=Result[QueryCount],
    response_class=JSONResponse,
    description="获取接收消息数量",
)
async def _(bot_id: str | None = None) -> Result[QueryCount]:
    try:
        return Result.ok(await ApiDataSource.get_all_chat_count(bot_id), "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_all_chat_count 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_all_call_count",
    dependencies=[authentication()],
    response_model=Result[QueryCount],
    response_class=JSONResponse,
    description="获取调用次数",
)
async def _(bot_id: str | None = None) -> Result[QueryCount]:
    try:
        return Result.ok(await ApiDataSource.get_all_call_count(bot_id), "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_all_call_count 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "get_fg_count",
    dependencies=[authentication()],
    response_model=Result[dict[str, int]],
    response_class=JSONResponse,
    description="好友/群组数量",
)
async def _(bot_id: str) -> Result[dict[str, int]]:
    try:
        bot = nonebot.get_bot(bot_id)
        data = {
            "friend_count": len(await BotUtils.get_friend_list(bot)),
            "group_count": len(await BotUtils.get_group_list(bot)),
        }
        return Result.ok(data, "拿到信息啦!")
    except (ValueError, KeyError):
        return Result.warning_("指定Bot未连接...")
    except Exception as e:
        log.error(f"{router.prefix}/get_fg_count 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_nb_data",
    dependencies=[authentication()],
    response_model=Result[NonebotData],
    response_class=JSONResponse,
    description="获取nb数据",
)
async def _() -> Result[NonebotData]:
    global run_time
    return Result.ok(NonebotData(config=driver.config, run_time=int(run_time)))


@router.get(
    "/get_nb_config",
    dependencies=[authentication()],
    response_model=Result[Config],
    response_class=JSONResponse,
    description="获取nb配置",
)
async def _() -> Result[Config]:
    return Result.ok(driver.config)


@router.get(
    "/get_run_time",
    dependencies=[authentication()],
    response_model=Result[int],
    response_class=JSONResponse,
    description="获取nb运行时间",
)
async def _() -> Result[int]:
    global run_time
    return Result.ok(int(run_time))


@router.get(
    "/get_active_group",
    dependencies=[authentication()],
    response_model=Result[list[ActiveGroup] | dict],
    response_class=JSONResponse,
    description="获取活跃群聊（可选 index/size 分页）",
)
async def _(
    date_type: QueryDateType | None = None,
    bot_id: str | None = None,
    index: int | None = None,
    size: int | None = None,
) -> Result[list[ActiveGroup] | dict]:
    try:
        normalize_page(index, size)
        items = await ApiDataSource.get_active_group(date_type, bot_id)
        return Result.ok(paginate(items, index, size), "拿到信息啦!")
    except ValueError as e:
        return Result.fail(str(e), 400)
    except Exception as e:
        log.error(f"{router.prefix}/get_active_group 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.get(
    "/get_hot_plugin",
    dependencies=[authentication()],
    response_model=Result[list[HotPlugin] | dict],
    response_class=JSONResponse,
    description="获取热门插件（可选 index/size 分页）",
)
async def _(
    date_type: QueryDateType | None = None,
    bot_id: str | None = None,
    index: int | None = None,
    size: int | None = None,
) -> Result[list[HotPlugin] | dict]:
    try:
        normalize_page(index, size)
        items = await ApiDataSource.get_hot_plugin(date_type, bot_id)
        return Result.ok(paginate(items, index, size), "拿到信息啦!")
    except ValueError as e:
        return Result.fail(str(e), 400)
    except Exception as e:
        log.error(f"{router.prefix}/get_hot_plugin 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.post(
    "/change_bot_status",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="修改bot全局开关",
)
async def _(param: BotStatusParam):
    try:
        if await BotManager.get_bot_status(param.bot_id) != param.status:
            await BotManager().toggel_bot_status(param.bot_id)
        return Result.ok(info="修改bot全局开关成功！")
    except (ValueError, KeyError):
        return Result.fail("Bot未初始化...")


@router.get(
    "/get_bot_config",
    dependencies=[authentication()],
    response_model=Result[Statu],
    response_class=JSONResponse,
    description="获取机器人专项配置",
)
async def get_bot_config(bot_id: str) -> Result[Statu]:
    try:
        return Result.ok(BotStatus.sync_from_cache(bot_id))
    except Exception as e:
        log.error(f"{router.prefix}/get_bot_config 调用错误:{str_traceback(e)}")
        return Result.fail(f"获取机器人配置失败: {e}")


@router.post(
    "/update_bot_config",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="更新机器人专项配置",
)
async def update_bot_config(param: BotStatusConfigParam) -> Result:
    try:
        await auth_ban.apply_blacklists(
            param.config.user_black_list,
            param.config.group_black_list,
            operator_id="webui",
        )
        statu = param.config
        if auth_ban.ban_cache.loaded:
            statu.user_black_list = auth_ban.ban_cache.active_ids(auth_ban.TARGET_USER)
            statu.group_black_list = auth_ban.ban_cache.active_ids(
                auth_ban.TARGET_GROUP
            )
        BotStatus.set_bot_status(param.bot_id, statu)
        return Result.ok(info="机器人专项配置已保存")
    except Exception as e:
        log.error(f"{router.prefix}/update_bot_config 调用错误:{str_traceback(e)}")
        return Result.fail(f"保存机器人配置失败: {e}")


@router.get(
    "/get_global_config",
    dependencies=[authentication()],
    response_model=Result[Statu],
    response_class=JSONResponse,
    description="获取机器人全局配置",
)
async def get_global_config() -> Result[Statu]:
    try:
        GlobalStatus.read_from_file()
        try:
            await auth_ban.refresh_cache()
        except Exception as e:
            log.warning(f"刷新封禁快照失败: {e}")
        GlobalStatus.sync_from_cache()
        return Result.ok(GlobalStatus.status)
    except Exception as e:
        log.error(f"{router.prefix}/get_global_config 调用错误:{str_traceback(e)}")
        return Result.fail(f"获取全局配置失败: {e}")


@router.post(
    "/update_global_config",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="更新机器人全局配置",
)
async def update_global_config(config: Statu) -> Result:
    try:
        await auth_ban.apply_blacklists(
            config.user_black_list,
            config.group_black_list,
            operator_id="webui",
        )
        GlobalStatus.status = config
        GlobalStatus.sync_from_cache()
        GlobalStatus.save_to_file()
        return Result.ok(info="机器人全局配置已保存")
    except Exception as e:
        log.error(f"{router.prefix}/update_global_config 调用错误:{str_traceback(e)}")
        return Result.fail(f"保存全局配置失败: {e}")


@router.get(
    "/get_block_module",
    dependencies=[authentication()],
    response_model=Result[BotBlockModule],
    response_class=JSONResponse,
    description="获取禁用模块",
)
async def _() -> Result[BotBlockModule]:
    try:
        return Result.ok(await ApiDataSource.get_bot_block_module(), "拿到信息啦!")
    except Exception as e:
        log.error(f"{router.prefix}/get_bot_block_module 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@router.post(
    "/update_service_manage",
    dependencies=[authentication()],
    response_model=Result,
    response_class=JSONResponse,
    description="修改bot全局开关",
)
async def _(param: BotManageUpdateParam):
    try:
        module_data = await ApiDataSource.get_bot_block_module()
        for s in param.block_plugins:
            if s in module_data.block_plugins:
                module_data.all_plugins.remove(s)
            else:
                BotManager().toggle_global_service(s)
        for s in module_data.block_plugins:
            BotManager().toggle_global_service(s)
        for t in param.block_tasks:
            if t in module_data.block_tasks:
                module_data.block_tasks.remove(t)
            else:
                job = SchedulerController.get_job_by_id(t)
                if job is None:
                    log.warning(f"任务 {t} 不存在，跳过暂停")
                else:
                    job.pause()
        for t in module_data.block_tasks:
            job = SchedulerController.get_job_by_id(t)
            if job is None:
                log.warning(f"任务 {t} 不存在，跳过恢复")
            else:
                job.resume()
        return Result.ok()
    except Exception as e:
        log.error(f"{router.prefix}/update_bot_manage 调用错误:{str_traceback(e)}")
        return Result.fail(f"发生了一点错误捏 {type(e)}: {e}")


@ws_router.websocket("/system_status")
async def system_status_realtime(websocket: WebSocket):
    # 共享采样广播：psutil 采集由 STATUS_BROADCASTER 单任务承担，
    # 连接只做订阅，不再每连接独立计算

    def build(handshake: dict, enqueue: Callable[[str], None]) -> Callable[[], None]:
        # 立即回放最近一次快照，前端不用等一个采样周期
        if STATUS_BROADCASTER.last_payload:
            enqueue(STATUS_BROADCASTER.last_payload)
        STATUS_BROADCASTER.add_listener(enqueue)
        return lambda: STATUS_BROADCASTER.remove_listener(enqueue)

    await serve_publisher(websocket, build, queue_max=4)
