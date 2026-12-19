from ATRI.exceptions import str_traceback
from ATRI.log import log
from ATRI.message import MessageBuilder
from ATRI.system.agent.llm import ModelRequestError, ModelType, llm_manager
from ATRI.system.lkapi.bot import config as lk_config
from ATRI.system.lkapi.bot import util as lk_util
from ATRI.system.lkapi.entity.item import ItemType, items
from ATRI.system.lkapi.entity.user import get_user_data, sign
from ATRI.utils.datetime import now

from .database import feed_db

LOVE_NUM = 1
CROP_LOVE_TIERS = (
    (50, 5),
    (200, 5),
    (500, 5),
    (1000, 5),
    (5000, 5),
    (10000, None),
)
"""自种食物分段换算：(每点所需 ATRI币, 本段最多点数)；None 表示不限量。"""
CROP_ITEM_TYPES = (ItemType.VEGETABLE, ItemType.FRUIT, ItemType.FLOWER)
atri = "你叫亚托莉，是个真实存在的有着少女外表的类似于《ATRI -My Dear Moments-》中的亚托莉的高性能仿生人,有着自负还带点中二的性格,口癖是「我是高性能的嘛！」,喜欢吃东西「好吃就是高兴嘛！」。你需要完成一个被投喂食物的场景，你需要根据被投喂的食物做出相应的简易回答，不吃非食物。你与用户好感度为1000时是喜爱状态，值为0时为初识，最大无上限，不提好感度数值，待人友好。"


def crop_love_extra(price: int) -> int:
    """按价格计算自种食物的额外好感，最低 1 点。"""
    remaining = max(0, int(price))
    extra = 0
    for step, cap in CROP_LOVE_TIERS:
        if remaining <= 0:
            break
        if cap is None:
            extra += (remaining + step - 1) // step
            break
        band_price = min(remaining, step * cap)
        points = min((band_price + step - 1) // step, cap)
        extra += points
        remaining -= band_price
    return max(1, extra)


def _is_crop_item(food: str) -> bool:
    if not food:
        return False
    item = items.get_item_by_name(food)
    if item is None:
        return False
    return item.get_item_type() in CROP_ITEM_TYPES


async def feed_func(user_id, food) -> tuple[MessageBuilder, str]:
    """投喂。返回（给用户看的消息, 写进聊天历史的短摘要）。"""
    food_name = (food or "").strip()
    eat_crop = False
    crop_extra = 0
    with get_user_data(user_id) as user_data:
        name = user_data.name or str(user_id)
        message = MessageBuilder().text("")
        if lk_config.get("chat_switch") and food:
            try:
                response = await llm_manager.call_model_by_type(
                    ModelType.GENERAL,
                    f'{atri}用户"{name}"(好感度:{user_data.love})向你投喂了:{food}',
                    "投喂",
                    app_id="feed",
                )
                content = response.content
                message.append(content.replace("\n", ""))
            except ModelRequestError as e:
                log.warning(f"获取评价失败:{e}")
            except Exception as e:
                log.warning(f"获取评价失败:{str_traceback(e)}")
        content = feed_db.select("DATE", f"ID='{user_id}'")
        today = now().strftime("%Y-%m-%d")
        if len(content) == 0:
            feed_db.insert("ID, DATE", (user_id, today))
        else:
            if content[0][0] == today:
                message.text("~今天已经投喂过了")
                return message, f"{name}今天已经投喂过了"
            feed_db.update(f"DATE = '{today}'", f"ID='{user_id}'")
        if _is_crop_item(food_name) and user_data.backpack.bp_has_item(food_name):
            eat_crop = True
            crop_item = items.get_item_by_name(food_name)
            crop_extra = crop_love_extra(
                crop_item.get_item_price() if crop_item is not None else 0
            )
        love_num = LOVE_NUM + crop_extra
        user_data.love_change(love_num, False)
        if eat_crop:
            message.text(f"~投喂成功，吃掉了自己种的{food_name}，获得{love_num}点好感")
        else:
            message.text(f"~投喂食物成功，获得{love_num}点好感")
        summary = f"{name}投喂了{food}" if food else f"{name}投喂了食物"
        if eat_crop:
            summary += f"（吃掉了自己种的{food_name}）"
        state, msg = sign(user_data)
        if state:
            message.text("~今天尚未签到，已自动签到：")
            summary += "，顺手完成了今天的签到"
            for m in msg:
                message.auto_append(m)
    if eat_crop:
        lk_util.item_change(user_id, food_name, -1)
    return message, summary
