import inspect
import re
from collections.abc import Callable

from nonebot.adapters.onebot.v11 import (
    Bot,
    FriendRequestEvent,
    GroupRequestEvent,
    Message,
    MessageEvent,
)
from nonebot.matcher import Matcher
from nonebot.params import ArgPlainText, CommandArg

from ATRI.adapter import view
from ATRI.auth.ban import purge_expired
from ATRI.exceptions import friendly_error
from ATRI.message import MessageBuilder, PageMessage
from ATRI.permission import ADMIN, MASTER
from ATRI.rule import to_bot
from ATRI.service import Service
from ATRI.utils.datetime import now_timestamp

from .data_source import BotManager
from .models import RequestInfo
from .plugin import NonebotPluginManager

_QUIT_ARGS = ["算了", "罢了"]


def handle_command(
    plugin_matcher: type[Matcher],
    func: Callable,
    success_msg: str,
):
    @plugin_matcher.handle()
    async def handle_cmd(matcher: Matcher, args: Message = CommandArg()):
        msg = args.extract_plain_text()
        if msg:
            matcher.set_arg("target", args)

    @plugin_matcher.got("target", "要操作的目标是？")
    async def handle_target(event: MessageEvent, target: str = ArgPlainText("target")):
        if target in _QUIT_ARGS:
            await plugin_matcher.finish("好吧")

        try:
            func_argcount = func.__code__.co_argcount
            if inspect.iscoroutinefunction(func):
                if func_argcount == 3:
                    result = await func(target, event)
                else:
                    result = await func(target)
            else:
                result = func(target, event) if func_argcount == 3 else func(target)
            msg = success_msg.format(target)
            if type(result) is bool:
                msg += "启用" if result else "禁用"
            if type(result) is str:
                msg = result
            await plugin_matcher.send(msg)
        except Exception as e:
            await plugin_matcher.send(friendly_error(e, f"操作 {target}"))


def _parse_ban_args(text: str) -> tuple[str, float, str]:
    """解析 ``目标 [时长分钟] [原因]``。

    第二段能转成数字就当时长，否则整段都算原因（保持旧写法可用）。
    """
    parts = text.split(maxsplit=2)
    target = parts[0]
    minutes = 0.0
    reason = ""
    if len(parts) >= 2:
        try:
            minutes = max(0.0, float(parts[1]))
        except ValueError:
            reason = " ".join(parts[1:]).strip()
        else:
            if len(parts) == 3:
                reason = parts[2].strip()
    return target, minutes, reason


def _duration_text(minutes: float) -> str:
    if minutes <= 0:
        return "永久"
    if minutes < 60:
        return f"{minutes:g} 分钟"
    if minutes % 60 == 0:
        return f"{minutes // 60:g} 小时"
    return f"{minutes / 60:.1f} 小时"


def _ban_message(kind: str, target: str, minutes: float, reason: str) -> str:
    text = f"{kind} {target} 已封禁（{_duration_text(minutes)}）"
    if reason:
        text += f"，原因：{reason}"
    return text


plugin = (
    Service("管理", "控制 ATRI 的各项服务", "1.2.2", Service.ServiceType.SYSTEM)
    .permission(MASTER)
    .allow_switch(False)
)

block_user = plugin.on_command("封禁用户", "阻止目标用户使用 ATRI，可附时长与原因")


async def _do_block_user(event: MessageEvent, text: str) -> None:
    target, minutes, reason = _parse_ban_args(text)
    await BotManager().block_user(
        target,
        duration_minutes=minutes,
        reason=reason,
        operator_id=str(event.get_user_id()),
    )
    await block_user.finish(_ban_message("用户", target, minutes, reason))


@block_user.handle()
async def _(event: MessageEvent, args: Message = CommandArg()):
    text = args.extract_plain_text().strip()
    if text:
        await _do_block_user(event, text)


@block_user.got("target", "要封禁的目标是？")
async def _(event: MessageEvent, target: str = ArgPlainText("target")):
    if target in _QUIT_ARGS:
        await block_user.finish("好吧")
    await _do_block_user(event, target)


unblock_user = plugin.on_command("解封用户", "对被阻止的用户解封")
handle_command(unblock_user, BotManager().unblock_user, "用户 {} 已解封")

block_group = plugin.on_command("封禁群", "阻止目标群所有人使用 ATRI，可附时长与原因")


async def _do_block_group(event: MessageEvent, text: str) -> None:
    target, minutes, reason = _parse_ban_args(text)
    await BotManager().block_group(
        target,
        duration_minutes=minutes,
        reason=reason,
        operator_id=str(event.get_user_id()),
    )
    await block_group.finish(_ban_message("群", target, minutes, reason))


@block_group.handle()
async def _(event: MessageEvent, args: Message = CommandArg()):
    text = args.extract_plain_text().strip()
    if text:
        await _do_block_group(event, text)


@block_group.got("target", "要封禁的目标是？")
async def _(event: MessageEvent, target: str = ArgPlainText("target")):
    if target in _QUIT_ARGS:
        await block_group.finish("好吧")
    await _do_block_group(event, target)


unblock_group = plugin.on_command("解封群", "对被阻止的群解封")
handle_command(unblock_group, BotManager().unblock_group, "群 {} 已解封")

group_switch = plugin.on_command("群开关", "在本群启用/禁用 ATRI", permission=ADMIN)


@group_switch.handle()
async def _(event: MessageEvent):
    try:
        enabled = await BotManager().toggle_group_enabled(event)
    except Exception as e:
        await group_switch.finish(friendly_error(e, "切换群开关"))
    await group_switch.finish(f"本群已{'启用' if enabled else '禁用'} ATRI")


group_level = plugin.on_command("群权限", "设置用户在本群的权限等级", permission=ADMIN)


@group_level.handle()
async def _(event: MessageEvent, args: Message = CommandArg()):
    if not view.is_group(event):
        await group_level.finish("该功能只能在群聊中使用")
    parts = args.extract_plain_text().strip().split(maxsplit=1)
    if len(parts) != 2:
        await group_level.finish("用法：/群权限 用户ID 等级")
    target, raw_level = parts
    try:
        level = int(raw_level)
    except ValueError:
        await group_level.finish("等级需要是整数")
    await BotManager().set_user_level(str(event.group_id), target, level)
    await group_level.finish(f"已把用户 {target} 在本群的等级设为 {level}")


group_level_list = plugin.on_command(
    "群权限列表", "查看本群设置的权限等级", permission=ADMIN
)


@group_level_list.handle()
async def _(event: MessageEvent):
    if not view.is_group(event):
        await group_level_list.finish("该功能只能在群聊中使用")
    levels = await BotManager().get_group_levels(str(event.group_id))
    if not levels:
        await group_level_list.finish("本群还没有设置权限等级")
    rows = [f"{user_id} | {level}" for user_id, level in sorted(levels.items())]
    await PageMessage(rows, header="用户ID | 等级\n").send_message(group_level_list)


toggle_global_service = plugin.on_command("全局控制", "全局禁用/启用某一服务")
handle_command(
    toggle_global_service,
    BotManager().toggle_global_service,
    "服务 {} 已全局",
)

toggle_group_service = plugin.on_command(
    "控制", "针对所在群禁用/启用某一服务", permission=ADMIN
)
handle_command(
    toggle_group_service,
    BotManager().toggle_group_service,
    "服务 {} 已针对本群",
)

toggle_service_white_list = plugin.on_command("白名单", "禁用/启用某一服务的白名单")
handle_command(
    toggle_service_white_list,
    BotManager().toggle_service_white_list,
    "服务 {} 白名单已",
)

track_error = plugin.on_command(
    "追踪", "根据ID获取对应报错信息；不带ID时列出最近错误", aliases={"track"}
)


@track_error.handle()
async def _(args: Message = CommandArg()):
    trace_id = args.extract_plain_text().strip()
    try:
        result = await BotManager().track_error(trace_id)
    except Exception as e:
        await track_error.finish(friendly_error(e, "查询追踪信息"))
    await track_error.finish(result)


apply_friend_req = plugin.on_command("同意好友", "根据申请码同意对应好友申请")
handle_command(apply_friend_req, BotManager().apply_friend_req, "已同意该申请")

reject_friend_req = plugin.on_command("拒绝好友", "根据申请码拒绝对应好友申请")
handle_command(reject_friend_req, BotManager().reject_friend_req, "已拒绝该申请")

apply_group_req = plugin.on_command("同意邀请", "根据申请码同意对应群邀请")
handle_command(apply_group_req, BotManager().apply_group_req, "已同意该邀请")

reject_group_req = plugin.on_command("拒绝邀请", "根据申请码拒绝对应群邀请")
handle_command(reject_group_req, BotManager().reject_group_req, "已拒绝该邀请")

toggle_user_service = plugin.on_regex(
    r"对用户(.*?)(启用|禁用)(.*)", "针对单一用户禁用/启用某一服务"
)


@toggle_user_service.handle()
async def _(event: MessageEvent):
    msg = str(event.get_message()).strip()
    reg = re.findall("对用户(.*?)(启用|禁用)(.*)", msg)[0]
    target_user = reg[0]
    target_service = reg[2]

    try:
        result = BotManager().toggle_user_service(target_service, target_user)
    except Exception as e:
        await toggle_user_service.finish(
            friendly_error(e, f"设置用户 {target_user} 的服务")
        )
    await toggle_user_service.finish(
        f"已{'允许' if result else '禁止'}用户 {target_user} 使用 {target_service}"
    )


toggle_group_service_white_list = plugin.on_regex(
    r"(.*)白名单(添加|移除)群(.*)", "在某一服务的白名单中移除/添加某群"
)


@toggle_group_service_white_list.handle()
async def _(event: MessageEvent):
    msg = str(event.get_message()).strip()
    reg = re.findall("(.*)白名单(添加|移除)群(.*)", msg)[0]
    target_service = reg[0]
    target_group = reg[2]
    try:
        result = BotManager().toggle_group_service_white_list(
            target_service, target_group
        )
    except Exception as e:
        await toggle_group_service_white_list.finish(
            friendly_error(e, f"设置 {target_service} 的白名单")
        )
    await toggle_user_service.finish(
        f"{target_service} 的白名单已{'添加' if result else '移除'}群 {target_group}"
    )


friend_req = plugin.on_request("好友申请", "好友申请检测")


@friend_req.handle()
async def _(event: FriendRequestEvent):
    apply_code = event.flag
    user_id = event.get_user_id()
    apply_comment = event.comment
    now_time = str(now_timestamp())

    raw_data = await BotManager().load_friend_req()
    data = raw_data.model_dump()
    data["data"][apply_code] = RequestInfo(
        user_id=user_id,
        comment=apply_comment,
        time=now_time,
    ).model_dump()
    await BotManager().store_friend_req(data)

    result = (
        MessageBuilder("咱收到一条好友请求！")
        .text(f"请求人：{user_id}")
        .text(f"申请信息：{apply_comment}")
        .text(f"申请码：{apply_code}")
        .text("Tip：好友申请列表")
    )
    await plugin.send_to_master(result)


group_req = plugin.on_request("应邀入群", "应邀入群检测")


@group_req.handle()
async def _(event: GroupRequestEvent):
    if event.sub_type != "invite":
        return

    apply_code = event.flag
    target_group = event.group_id
    user_id = event.get_user_id()
    apply_comment = event.comment
    now_time = str(now_timestamp())

    raw_data = await BotManager().load_group_req()
    data = raw_data.model_dump()
    data["data"][apply_code] = RequestInfo(
        user_id=user_id,
        comment=apply_comment + f"(目标群{target_group})",
        time=now_time,
    ).model_dump()
    await BotManager().store_group_req(data)

    result = (
        MessageBuilder("咱收到一条应邀入群请求！")
        .text(f"申请人：{user_id}")
        .text(f"申请信息：{apply_comment}")
        .text(f"申请码：{apply_code}")
        .text(f"目标群：{target_group}")
        .text("Tip：群邀请列表")
    )
    await plugin.send_to_master(result)


get_friend_req_list = plugin.on_command("好友申请列表", "获取好友申请列表")


@get_friend_req_list.handle()
async def _():
    data = await BotManager().load_friend_req()
    if not data:
        await get_friend_req_list.finish("当前没有申请")

    cache_list = []
    for i in data.data:
        apply_code = i
        apply_data = data.data[i]
        apply_user = apply_data.user_id
        apply_comment = apply_data.comment
        cache_list.append(f"{apply_user} | {apply_comment} | {apply_code}")

    await PageMessage(cache_list, header="申请人ID | 申请信息 | 申请码\n").send_message(
        get_friend_req_list
    )
    await get_friend_req_list.finish("Tip: 使用 同意/拒绝好友 [申请码] 以决定")


get_group_req_list = plugin.on_command("群邀请列表", "获取群邀请列表")


@get_group_req_list.handle()
async def _():
    data = await BotManager().load_group_req()
    if not data:
        await get_group_req_list.finish("当前没有申请")

    cache_list = []
    for i in data.data:
        apply_code = i
        apply_data = data.data[i]
        apply_user = apply_data.user_id
        apply_comment = apply_data.comment
        cache_list.append(f"{apply_user} | {apply_comment} | {apply_code}")

    await PageMessage(cache_list, header="申请人ID | 申请信息 | 申请码\n").send_message(
        get_group_req_list
    )
    await get_group_req_list.finish("Tip: 使用 同意/拒绝邀请 [申请码] 以决定")


recall_msg = plugin.on_command("撤回", "撤回 ATRI 已发送的信息", to_bot())


@recall_msg.handle()
async def _recall_msg(bot: Bot, event: MessageEvent):
    try:
        recall_id = event.reply.message_id  # type: ignore
    except Exception:
        await recall_msg.finish("无法获取必要信息...没法撤回惹...")

    await bot.delete_msg(message_id=recall_id)


add_nonebot_plugin = plugin.on_command("nb.添加插件", "添加来自 NoneBot 商店的插件")


@add_nonebot_plugin.got("plugin_name", "插件名呢?")
async def _(plugin_name: str = ArgPlainText("plugin_name")):
    nbm = NonebotPluginManager().assign_plugin(plugin_name)

    if nbm.plugin_is_exist(True):
        await add_nonebot_plugin.finish("该插件已存在")

    if not (plugin_info := nbm.get_plugin_info()):
        await add_nonebot_plugin.finish("未找到该插件")

    msg = (
        MessageBuilder(f"[{plugin_name}]")
        .text(f"名称: {plugin_info.name}")
        .text(f"说明: {plugin_info.desc}")
        .text(f"作者: {plugin_info.author}")
        .text(f"插件主页: {plugin_info.homepage}")
        .text(f"{'' if plugin_info.is_official else '[!] 非'}官方插件")
    )
    await add_nonebot_plugin.send(msg)


@add_nonebot_plugin.got("att", "是否安装(y/n)")
async def _(
    att: str = ArgPlainText("att"), plugin_name: str = ArgPlainText("plugin_name")
):
    if att not in ["y", "Y", "是"]:
        await add_nonebot_plugin.finish("反悔了呢")

    nbm = NonebotPluginManager().assign_plugin(plugin_name)
    result = nbm.add_plugin()
    await add_nonebot_plugin.finish(result)


remove_nonebot_plugin = plugin.on_command(
    "nb.移除插件", "移除来自 NoneBot 商店的插件", aliases={"nb.删除插件", "nb.卸载插件"}
)


@remove_nonebot_plugin.got("plugin_name", "要移除的插件名呢?")
@remove_nonebot_plugin.got("att", "确定吗(y/n)")
async def _(
    att: str = ArgPlainText("att"), plugin_name: str = ArgPlainText("plugin_name")
):
    if att not in ["y", "Y", "是"]:
        await remove_nonebot_plugin.finish("反悔了呢")

    nbm = NonebotPluginManager().assign_plugin(plugin_name)
    result = nbm.remove_plugin()
    await remove_nonebot_plugin.finish(result)


upgrade_nonebot_plugin = plugin.on_command(
    "nb.更新插件", "更新来自 NoneBot 商店的插件", aliases={"nb.升级插件"}
)


@upgrade_nonebot_plugin.handle()
async def _(event: MessageEvent):
    result = NonebotPluginManager().upgrade_plugin()
    if not result:
        await upgrade_nonebot_plugin.finish("当前没有插件可更新...")

    msg = "更新完成~! 成功更新:" + "\n".join(map(str, result))
    await upgrade_nonebot_plugin.finish(msg)


from ATRI import driver  # noqa: E402

from .listener import init_listener  # noqa: E402

driver().on_startup(init_listener)
driver().on_startup(NonebotPluginManager().get_store_list)
driver().on_startup(NonebotPluginManager().load_plugin)
plugin.scheduler_jobs().add_job(
    NonebotPluginManager().get_store_list,
    "NoneBot商店刷新",
    "interval",
    hours=1,
    max_instances=3,
    misfire_grace_time=60,
)
plugin.scheduler_jobs().add_job(
    purge_expired,
    "过期封禁清理",
    "interval",
    hours=24,
    max_instances=1,
    misfire_grace_time=600,
)
