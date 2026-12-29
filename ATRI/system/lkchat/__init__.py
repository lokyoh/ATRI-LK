import os
import random
from random import choice

from nonebot.adapters.onebot.v11 import Bot
from nonebot.adapters.onebot.v11.event import (
    GroupMessageEvent,
    MessageEvent,
    PokeNotifyEvent,
)
from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.adapters.qq import MessageEvent as QQMessageEvent
from nonebot.matcher import Matcher
from nonebot.typing import T_State

from ATRI import IMG_DIR
from ATRI.adapter import view
from ATRI.log import log
from ATRI.message import (
    ATRIMessage,
    MessageBuilder,
    img_msg_from_path,
)
from ATRI.permission import MASTER
from ATRI.service import Service
from ATRI.system.agent.agent.explanations import add_word
from ATRI.system.agent.agent.user import get_user_info, save_user_info
from ATRI.system.htmlrender import md_to_pic

from .config import LKChatConfig

plugin = Service(
    "聊天", "ATRI进行聊天处理的插件", "0.10.2", Service.ServiceType.ENTERTAINMENT
).main_cmd("聊天")
config: LKChatConfig = plugin.add_plugin_config(LKChatConfig)

from .data_source import (  # noqa: E402
    REPLY_MESSAGE,
    PreChatEvent,
    call_agent,
    get_atri_memory,
    get_random_atri,
    match_atri_img,
    match_atri_voice,
    pre_chat_event,
    qq_call_agent,
)

on_talk = plugin.on_message(
    "机器人聊天", "和亚托莉愉快的聊天、交流吧", priority=990, block=False
)


@on_talk.handle()
async def _(event: GroupMessageEvent, matcher: Matcher, bot: Bot, state: T_State):
    group_id = str(event.group_id)
    if config.get("chat_switch") and group_id in config.get("whit_list", []):
        await call_agent(event, matcher, bot, state)
        return
    await pre_chat_event.notify(PreChatEvent(matcher, event))
    text = event.original_message.extract_plain_text()
    if event.to_me:
        voice = match_atri_voice(text)
        if voice:
            await on_talk.send(voice[0])
            await on_talk.finish(voice[1])
    else:
        img = match_atri_img(text)
        if img:
            await on_talk.finish(img)


@on_talk.handle()
async def _(
    event: GroupMessageCreateEvent, matcher: Matcher, bot: QQBot, state: T_State
):
    group_id = str(event.group_id)
    if config.get("chat_switch") and group_id in config.get("whit_list", []):
        await qq_call_agent(event, matcher, bot, state)


word_add = plugin.cmd_as_group(
    "添加解释",
    "为词语添加解释，用法：/聊天.添加解释 词语 解释 重要度(0-100越大越重要)",
    permission=MASTER,
)


@word_add.handle()
async def _(event: MessageEvent | QQMessageEvent):
    k = event.get_plaintext().split(" ")
    if len(k) != 4:
        await word_add.finish("格式错误")
    try:
        add_word(k[1], k[2], int(k[3]))
    except Exception:
        await word_add.finish("输入错误")
    await word_add.finish(f"添加{k[1]}:{k[2]}成功")


show_mem = plugin.cmd_as_group("查看记忆", "查看亚托莉对你的记忆")


@show_mem.handle()
async def _(event: MessageEvent | QQMessageEvent):
    user_id = event.get_user_id()
    user_info = get_user_info(user_id)
    mem = user_info.memory
    if len(mem) == 0:
        await show_mem.finish("暂时没有对你的记忆哦，快去与亚托莉多多交流吧")
    if view.mtype(event) == view.QQ:
        md_mem = get_atri_memory(mem, 1)
    else:
        md_mem = get_atri_memory(mem)
    await show_mem.finish(await ATRIMessage(event).md(md_mem))


del_mem = plugin.cmd_as_group("删除记忆", "删除亚托莉对你的记忆")


@del_mem.handle()
async def _(event: MessageEvent | QQMessageEvent):
    k = event.get_plaintext().split(" ")
    if len(k) != 2:
        await del_mem.finish("格式错误")
    try:
        user_id = event.get_user_id()
        user_info = get_user_info(user_id)
        num = int(k[1])
        if not 1 <= num <= len(user_info.memory):
            await del_mem.finish(f"标号超出范围，当前共 {len(user_info.memory)} 条记忆")
        removed = user_info.memory.pop(num - 1)
        save_user_info(user_id, user_info)
        msg = MessageBuilder().text(f"已删除第 {num} 条记忆：{removed}")
        if user_info.memory and view.mtype(event) == view.ONEBOT:
            msg.image(await md_to_pic(get_atri_memory(user_info.memory)))
    except Exception:
        await del_mem.finish("输入错误")
    await del_mem.finish(msg)


poke = plugin.on_notice("戳一戳", "处理戳一戳事件")


@poke.handle()
async def _(event: PokeNotifyEvent, bot: Bot, matcher: Matcher):
    if event.is_tome():
        rand = random.random()
        if rand < 0.10:
            a_v = get_random_atri()
            if a_v:
                await poke.send(a_v[0])
                await poke.send(a_v[1])
        elif rand < 0.30:
            img_list = os.listdir(IMG_DIR / "atri")
            if len(img_list) == 0:
                return
            img = choice(img_list)
            await poke.send(img_msg_from_path(IMG_DIR / "atri" / img))
        elif rand < 0.70:
            await poke.send(choice(REPLY_MESSAGE), at_sender=True)
        else:
            try:
                if event.group_id:
                    await bot.call_api(
                        "group_poke", user_id=event.user_id, group_id=event.group_id
                    )
                else:
                    await bot.call_api("friend_poke", user_id=event.user_id)
            except Exception:
                log.warning("戳一戳发送失败")
        matcher.stop_propagation()


atri_voice = plugin.on_command(cmd="亚托莉语音", docs="随机亚托莉语音")


@atri_voice.handle()
async def _(event: MessageEvent):
    # 只允许ob11机器人
    a_v = get_random_atri()
    if a_v:
        await atri_voice.send(a_v[0])
        await atri_voice.finish(a_v[1])
