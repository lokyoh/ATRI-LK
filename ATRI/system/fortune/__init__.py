import os
from datetime import date, datetime
from random import choice

import anyio
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.adapters.onebot.v11.helpers import Cooldown
from nonebot.adapters.qq import MessageEvent as QQMessageEvent

from ATRI.message import InlineKeyboardRow, MessageBuilder, QQMessage, img_msg_from_path
from ATRI.service import Service
from ATRI.system.fortune.qq import BTN_FORTUNE
from ATRI.system.help.qq import BTN_MENU
from ATRI.system.lkapi.bot import PLUGIN_DIR
from ATRI.system.lkapi.bot import util as lk_util
from ATRI.system.lkapi.entity.user import sign
from ATRI.system.lkapi.utils.picture import get_pic_from
from ATRI.system.lkapi.utils.qq import BIND_TIP
from ATRI.utils.img_editor import IMGEditor

from .link import get_or_create_today_fortune, get_today_fortune

plugin = Service("运势", "亚托莉的运势插件", "0.3.1", Service.ServiceType.ENTERTAINMENT)


def is_today_file(path) -> bool:
    if os.path.exists(path):
        modification_time = os.path.getmtime(path)
        modification_date = date.fromtimestamp(modification_time)
        today_date = date.today()
        if modification_date == today_date:
            return True
    return False


today_fortune = plugin.on_command("今日运势", "今日运势", aliases={"运势"})


@today_fortune.handle([Cooldown(60, prompt="今日运势已经发送了哦")])
async def _(event: MessageEvent):
    user_id = event.get_user_id()
    message = MessageBuilder().text("")
    if lk_util.is_valid_user(user_id):
        state, msg = sign(user_id)
        if state:
            message.text("今天尚未签到，已自动签到：")
            for m in msg:
                message.auto_append(m)
    else:
        message.text(f"{lk_util.bind_tip}才能够自动签到哦!")
    message.auto_append(await get_pic(user_id))
    await today_fortune.finish(message, at_sender=user_id)


@today_fortune.handle()
async def _(event: QQMessageEvent):
    user_id = event.get_user_id()
    save_dir = os.path.join(PLUGIN_DIR, "fortune")
    save_path = os.path.join(save_dir, f"{user_id}.md")
    has_record = get_today_fortune(user_id) is not None
    ft = get_or_create_today_fortune(user_id)
    md_msg = ""
    if has_record and is_today_file(save_path):
        async with await anyio.open_file(save_path, "r", encoding="utf-8") as f:
            md_msg = await f.read()
    else:
        message = MessageBuilder().text("")
        message.text("# 您的今日运势为:")
        message.text(f"## {ft['fortune']}")
        message.text(f"### {'★' * ft['level']}{'☆' * (5 - ft['level'])}")
        message.text(f"{choice(ft['content'])}")
        message.text(f"> 日期: {datetime.now().strftime('%Y年%m月%d日 %H:%M')}")
        message.text("> 仅供娱乐 相信科学 请勿迷信")
        if lk_util.is_valid_user(user_id):
            state, msg = sign(user_id)
            if state:
                message.text("### 今天尚未签到，已自动签到：")
                for m in msg:
                    message.auto_append(f"- {m}")
        else:
            message.text(f"### {BIND_TIP}才能够自动签到哦!")
        md_msg = message.done()
        os.makedirs(save_dir, exist_ok=True)
        async with await anyio.open_file(save_path, "w", encoding="utf-8") as f:
            await f.write(md_msg)
    md = QQMessage.md_msg(md_msg)
    kb = QQMessage.keyboard(content=InlineKeyboardRow(buttons=[BTN_FORTUNE, BTN_MENU]))
    await today_fortune.finish(md + kb)


async def get_pic(user_id):
    """获取签到卡片"""
    has_record = get_today_fortune(user_id) is not None
    f = get_or_create_today_fortune(user_id)
    return await _to_pic(f, user_id, use_cache=has_record)


async def _to_pic(f, user_id, *, use_cache: bool = True):
    save_dir = os.path.join(PLUGIN_DIR, "fortune")
    save_path = os.path.join(save_dir, f"{user_id}.jpg")
    if use_cache and is_today_file(save_path):
        return img_msg_from_path(save_path)
    os.makedirs(save_dir, exist_ok=True)
    (
        IMGEditor(await get_pic_from("local"))
        .resize(450, 800)
        .add_rectangle(10, 350, 430, 440, 192, 10)
        .add_text(30, 370, "您的今日运势为:", 30)
        .add_middle_text(225, 410, f["fortune"], 50)
        .add_middle_text(225, 465, f"{'★' * f['level']}{'☆' * (5 - f['level'])}", 50)
        .add_auto_text(
            30,
            520,
            f"{choice(f['content'])}",
            25,
            max_y=730,
            max_width=400,
            vertical_align="center",
        )
        .add_middle_text(
            225, 735, f"日期: {datetime.now().strftime('%Y年%m月%d日 %H:%M')}", 25
        )
        .add_middle_text(225, 765, "仅供娱乐 相信科学 请勿迷信", 20)
        .save_rgb(save_path)
    )
    return img_msg_from_path(save_path)
