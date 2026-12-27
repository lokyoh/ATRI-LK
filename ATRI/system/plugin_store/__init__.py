from nonebot.adapters.onebot.v11 import Message
from nonebot.exception import FinishedException
from nonebot.matcher import Matcher
from nonebot.params import ArgPlainText, CommandArg

from ATRI.exceptions import PluginError, friendly_error
from ATRI.message import MessageBuilder, PageMessage
from ATRI.permission import MASTER
from ATRI.plugin_deps import installed_plugin_versions
from ATRI.service import Service, ServiceTools

from .compat import PluginRequirement
from .compat import check as check_compat
from .data_source import (
    PluginEntry,
    PluginManager,
    PluginRuntimeManager,
    _same_version,
)

plugin = Service(
    "插件商店", "插件商店", "0.6.1", Service.ServiceType.SYSTEM
).permission(MASTER)

plugins = plugin.on_command("插件列表", "查看插件列表")

_YES = {"y", "Y", "是", "yes", "YES"}


def _confirmed(att: str) -> bool:
    """破坏性操作的二次确认：只认 ``y`` / ``是``，其余一律取消。"""
    return att.strip() in _YES


def _requirement_text(requirement: PluginRequirement) -> str:
    """把插件要求拼成一行可读文本，未声明时返回空串。"""
    parts = []
    if requirement.type:
        parts.append(f"种类:{requirement.type}")
    if requirement.framework:
        parts.append(f"框架:{requirement.framework}")
    return " ".join(parts)


def _compat_text(entry: PluginEntry) -> str:
    r = check_compat(entry.requirement, installed_plugin_versions())
    if r.status == "supported":
        return ""
    if r.status == "unknown":
        return "未知兼容性"
    return f"⚠{r.label}"


async def _install_state(plugin_name: str, version: str, repo: str = ""):
    """返回 (安装状态, 展示用版本号)，仓库型插件按 meta.yml 比对。"""
    if plugin_name not in ServiceTools.service_list:
        return "未安装", version
    try:
        if repo:
            r = await PluginManager.check_github_plugin_update(repo)
            if r["has_update"]:
                return "需更新", f"{r['local_version']}->{r['remote_version']}"
            return "已安装", version
        now_version = ServiceTools(plugin_name).load_service().version
        if not _same_version(now_version, version):
            return "需更新", f"{now_version}->{version}"
        return "已安装", version
    except PluginError:
        raise
    except Exception:
        return "已安装", version


@plugins.handle()
async def _():
    plugin_list = await PluginManager.get_plugin_list()
    items = []
    for i, _plugin in enumerate(plugin_list, 1):
        entry = PluginEntry.from_mapping(_plugin, plugin_list[_plugin])
        install, version = await _install_state(_plugin, entry.version, entry.repo)
        line = f"{i}.[{install}]{_plugin} {version}"
        extra = _requirement_text(entry.requirement)
        if extra:
            line += f" | {extra}"
        warning = _compat_text(entry)
        if warning:
            line += f" {warning}"
        items.append(line)
    if not items:
        await plugins.finish("商店里还没有插件")
    await PageMessage(items, header="插件列表:\n").send_message(plugins)


refresh = plugin.on_command("刷新插件列表", "从商店索引重新拉取插件列表")


@refresh.handle()
async def _():
    try:
        plugin_list = await PluginManager.refresh_list()
    except PluginError as e:
        await refresh.finish(f"刷新失败：{e.prompt}")
    except Exception as e:
        await refresh.finish(friendly_error(e, "刷新插件列表"))
    await refresh.finish(f"插件列表已刷新，共 {len(plugin_list)} 个插件")


plugin_info = plugin.on_command("插件详情", "查看指定插件详情")


@plugin_info.handle()
async def _(args: Message = CommandArg()):
    try:
        await PluginManager.get_plugin_list()
        await PluginManager.check_list()
    except PluginError as e:
        await plugin_info.finish(friendly_error(e, "获取插件信息"))
    plugin_name = args.extract_plain_text().replace(" ", "")
    if not plugin_name:
        await plugin_info.finish("请输入插件名")
    if plugin_name not in PluginManager.plugin_list:
        await plugin_info.finish(f"找不到插件 {plugin_name}")
    try:
        entry = await PluginManager.get_entry(plugin_name)
    except PluginError as e:
        await plugin_info.finish(e.prompt)
    install, version = await _install_state(plugin_name, entry.version, entry.repo)
    install = "√" + install if install != "未安装" else "×" + install
    message = (
        MessageBuilder()
        .text(f"{plugin_name} [{install}]")
        .text(f"版本:{version}")
        .text(f"作者:{entry.author}")
        .text(f"介绍:{entry.docs}")
    )
    compat = PluginManager.compat(entry)
    if entry.requirement.type:
        message.text(f"种类:{entry.requirement.type}")
    if entry.requirement.framework:
        message.text(f"基于框架:{entry.requirement.framework}")
    else:
        message.text("基于框架:未声明")
    detail = f"(当前框架{compat.framework or '未知'} 兼容范围{compat.supported})"
    message.text(f"兼容性:{compat.label}{detail}")
    if compat.reason and compat.status not in ("unknown",):
        message.text(f"说明:{compat.reason}")
    await plugin_info.finish(message)


add = plugin.on_command("添加插件", "添加指定插件（末尾加 -f 跳过确认）")


async def _do_install(plugin_name: str, force: bool) -> None:
    try:
        await PluginManager.install_plugin(plugin_name, True, force=force)
        await add.finish(f"{plugin_name}安装成功")
    except PluginError as e:
        await add.finish(e.prompt)
    except Exception:
        raise


@add.handle()
async def _(matcher: Matcher, args: Message = CommandArg()):
    try:
        await PluginManager.check_list()
    except PluginError as e:
        await add.finish(friendly_error(e, "获取插件信息"))
    raw = args.extract_plain_text().replace(" ", "")
    if not raw:
        await add.finish("请输入插件名")
    force = raw.endswith("-f")
    plugin_name = raw[:-2] if force else raw
    if not plugin_name:
        await add.finish("请输入插件名")
    if plugin_name in ServiceTools.service_list:
        await add.finish(f"插件 {plugin_name} 已经安装")
    if force:
        await _do_install(plugin_name, True)
    matcher.set_arg("plugin_name", Message(plugin_name))


@add.got("plugin_name", "要安装的插件名？")
@add.got("att", "安装会下载代码并安装依赖，确定吗(y/n)")
async def _(
    att: str = ArgPlainText("att"), plugin_name: str = ArgPlainText("plugin_name")
):
    if not _confirmed(att):
        await add.finish("已取消")
    await _do_install(plugin_name, False)


remove = plugin.on_command("移除插件", "移除指定插件")


async def _do_remove(plugin_name: str) -> None:
    try:
        await PluginManager.remove_plugin(plugin_name)
        await remove.finish(f"{plugin_name}移除成功")
    except PluginError as e:
        await remove.finish(e.prompt)
    except Exception:
        raise


@remove.handle()
async def _(matcher: Matcher, args: Message = CommandArg()):
    try:
        await PluginManager.check_list()
    except PluginError as e:
        await remove.finish(friendly_error(e, "获取插件信息"))
    plugin_name = args.extract_plain_text().replace(" ", "")
    if not plugin_name:
        await remove.finish("请输入插件名")
    matcher.set_arg("plugin_name", Message(plugin_name))


@remove.got("plugin_name", "要移除的插件名？")
@remove.got("att", "移除会删掉插件目录与它的私有依赖，确定吗(y/n)")
async def _(
    att: str = ArgPlainText("att"), plugin_name: str = ArgPlainText("plugin_name")
):
    if not _confirmed(att):
        await remove.finish("已取消")
    await _do_remove(plugin_name)


update = plugin.on_command("更新插件", "更新指定插件（末尾加 -f 强制更新）")


@update.handle()
async def _(args: Message = CommandArg()):
    try:
        await PluginManager.check_list()
    except PluginError as e:
        await update.finish(friendly_error(e, "获取插件信息"))
    raw = args.extract_plain_text().replace(" ", "")
    if not raw:
        await update.finish("请输入插件名")
    force = raw.endswith("-f")
    plugin_name = raw[:-2] if force else raw
    if not plugin_name:
        await update.finish("请输入插件名")
    _, msg = await PluginManager.update_plugin(plugin_name, force=force)
    await update.finish(msg)


check_update = plugin.on_command("检查插件更新", "检查所有的插件的更新")


@check_update.handle()
async def _():
    try:
        await PluginManager.refresh_list()
    except PluginError as e:
        await check_update.finish(f"获取插件信息失败：{e.prompt}")
    except Exception as e:
        await check_update.finish(friendly_error(e, "检查插件更新"))
    states = await PluginManager.check_updates()
    items = [
        f"{plugin_name} {version[0]}->{version[1]}"
        for plugin_name, version in states.items()
        if version
    ]
    if not items:
        await check_update.finish("所有插件都是最新的")
    await PageMessage(items, header="需要更新的插件:\n").send_message(check_update)


update_all = plugin.on_command("更新所有插件", "更新所有的插件")


@update_all.handle()
async def _():
    await update_all.send("将依次更新所有已安装插件，期间请勿重启。")


@update_all.got("att", "确定吗(y/n)")
async def _(att: str = ArgPlainText("att")):
    if not _confirmed(att):
        await update_all.finish("已取消")
    try:
        plugin_list = await PluginManager.refresh_list()
    except PluginError as e:
        await update_all.finish(f"获取插件信息失败：{e.prompt}")
    except Exception as e:
        await update_all.finish(friendly_error(e, "更新所有插件"))
    lines: list[str] = []
    for plugin_name in ServiceTools.service_list:
        if plugin_name in plugin_list:
            try:
                ok, msg = await PluginManager.update_plugin(plugin_name)
                if ok or msg.startswith("更新插件失败："):
                    lines.append(msg)
            except Exception as e:
                lines.append(friendly_error(e, f"更新插件 {plugin_name}"))
    if not lines:
        await update_all.finish("没有可更新的插件")
    await PageMessage(lines, header="更新情况(更新完成后请重启):\n").send_message(
        update_all
    )


reload = plugin.on_command("重载插件", "重新加载指定插件")


@reload.handle()
async def _(matcher: Matcher, args: Message = CommandArg()):
    plugin_name = args.extract_plain_text().replace(" ", "")
    if not plugin_name:
        await reload.finish("请输入插件名")
    matcher.set_arg("plugin_name", Message(plugin_name))


@reload.got("plugin_name", "要重载的插件名？")
@reload.got("att", "重载会重新执行插件初始化，确定吗(y/n)")
async def _(
    att: str = ArgPlainText("att"), plugin_name: str = ArgPlainText("plugin_name")
):
    if not _confirmed(att):
        await reload.finish("已取消")
    try:
        await PluginRuntimeManager.reload_plugin(plugin_name)
        await reload.finish(f"已重载插件{plugin_name}")
    except FinishedException:
        pass
    except PluginError as e:
        await reload.finish(e.prompt)
    except Exception as e:
        await reload.finish(friendly_error(e, f"重载插件{plugin_name}"))
