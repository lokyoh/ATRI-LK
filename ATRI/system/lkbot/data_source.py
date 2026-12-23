import secrets

from ATRI.bot import BotUtils
from ATRI.log import log
from ATRI.message import (
    ATRIMessage,
    MessageBuilder,
    MessageGroup,
    PageMessage,
    QQMessage,
)

from .data.item import items
from .data.shop import PURCHASE_PERIOD_LABELS, shops
from .data.user import user_level_manager, users
from .util import UserInfoEvent, lk_util, user_info_events


class LKBot:
    @staticmethod
    def auto_bind_user(user_id: str | int, nickname: str | None = None) -> str | None:
        """首次访问 LK 用户功能时自动创建账号并赠送改名卡。"""
        user_id = str(user_id)
        if lk_util.is_valid_user(user_id):
            return None
        if not items.has_item("改名卡"):
            raise RuntimeError("改名卡尚未加载，无法发放新用户赠礼")

        name = lk_util.clean_str(nickname or "")
        if (
            not name
            or len(name) > 64
            or not lk_util.is_valid_name(name)
            or name in users.get_name_list()
        ):
            name = ""

        start = secrets.randbelow(90_000) + 10_000
        preferred_name = name
        for offset in range(90_000):
            candidate = (
                preferred_name
                if offset == 0 and preferred_name
                else f"用户{(start + offset - 10_000) % 90_000 + 10_000:05d}"
            )
            if candidate in users.get_name_list() or not lk_util.is_valid_name(
                candidate
            ):
                continue
            if users.add_user(user_id, candidate):
                name = candidate
                break
            if lk_util.is_valid_user(user_id):
                return None
        else:
            raise RuntimeError("无法为新 LK 用户生成唯一名称")

        if not lk_util.item_change(user_id, "改名卡", 1):
            raise RuntimeError(f"为新 LK 用户 {user_id} 发放改名卡失败")

        log.info(f"自动绑定 LK 用户 {user_id}，名称：{name}，已赠送改名卡")
        return name

    @staticmethod
    def get_info(user_id):
        with users.get_user_data(user_id) as user:
            event = UserInfoEvent(user)
            event.add_result(f"用户 {user.name}:", 5)
            event.add_result(
                f"等级:{user.lvl} 升级还需要{user.get_lvl_exp() - user.left_exp}经验", 5
            )
            event.add_result(f"ATRI币:{user.money}", 5)
            event.add_result(f"好感:{user.love}", 5)
            msg = MessageBuilder()
            for r in user_info_events.notify(event).get_result():
                msg.auto_append(r)
            return msg

    @staticmethod
    def get_backpack_info(user_id):
        with users.get_user_data(user_id) as user_data:
            backpack = user_data.backpack.get_item_list()
            message_list = PageMessage(
                backpack,
                header=f"{lk_util.get_name(user_id)} 的背包:\n{'-' * 20}\n名称 - 类型 - 数量\n",
                footer=f"{'-' * 20}\n页数:{{page}} 物品总数:{{i}}/{{num}}",
            )
            return message_list

    @staticmethod
    def get_item_info(item_name):
        if not items.has_item(item_name):
            return f"找不到指定物品 {item_name}"
        item = items.get_item_by_name(item_name)
        return f"""{item_name}:
{item.get_item_info()}
类型:{item.get_item_type().value}
价值:{item.get_item_price_dis()}
可使用:{item.item_can_use()}"""

    @staticmethod
    def bind(user_id, name):
        name = lk_util.clean_str(name)
        if len(name) > 64 or name == "":
            return "那个...名称字数超出限制64或为空"
        if lk_util.is_valid_user(user_id):
            return f"那个...{user_id} 已绑定名称 {lk_util.get_name(user_id)} 啦"
        if not lk_util.is_valid_name(name):
            return "那个...这个名字不太合适吧"
        if users.add_user(user_id, name):
            return f"好欸！绑定名称 {name} 成功，咱又多了个新的朋友"
        return "那个...此名称已经被使用了，换个名字吧"

    @staticmethod
    def get_binding_secret(user_id):
        secret = users.create_binding_secret(user_id)
        if secret is None:
            return "请先绑定名称并创建主账号，再获取绑定密钥"
        return f"绑定密钥：{secret}\n有效期：1小时，成功绑定后立即失效"

    @staticmethod
    def bind_existing_account(user_id, secret):
        return users.bind_account_with_secret(user_id, secret)

    @staticmethod
    def unbind_account(user_id):
        return users.unbind_account(user_id)

    @staticmethod
    def force_bind_account(user_id, master_user_id):
        return users.force_bind_account(user_id, master_user_id)

    @staticmethod
    def force_unbind_account(user_id):
        return users.force_unbind_account(user_id)

    @staticmethod
    def get_shop_list():
        shop_l = shops.get_shop_names()
        message_list = PageMessage(
            shop_l,
            header=f"商店列表:\n{'-' * 20}\n",
            footer=f"{'-' * 20}\n页数:{{page}} 商店总数:{{i}}/{{num}}",
        )
        return message_list

    @staticmethod
    async def get_goods_list(shop_name, mtype: int = 0):
        message = MessageGroup()
        am = ATRIMessage(mtype)
        if not shops.has_shop(shop_name):
            return message.add_message(f"找不到商店名 {shop_name}")
        shop = shops.get_shop_by_name(shop_name)
        item_list = shop.get_goods_list()
        num = len(item_list)
        resp = f"# {shop.get_shop_name()}-商品列表:\n{shop.get_shop_info()}\n\n|编号|商品名称|货币|价格|限制|\n|:-:|:-:|:-:|:-:|:-:|\n"
        i = 0
        j = 1
        for item_name in item_list:
            if i == j * 20:
                resp += f"\n> 页数:{j} 商品总数:{i}/{num}"
                message.add_message(await am.md(resp))
                resp = "|编号|商品名称|货币|价格|限制|\n|:-:|:-:|:-:|:-:|:-:|\n"
                j += 1
            i += 1
            index = shop.get_goods_index(item_name)
            purchase_limit = shop.get_goods_limit_by_index(index)
            period_limits = shop.get_goods_period_limits_by_index(index) or {}
            limit_parts = []
            if purchase_limit:
                limit_parts.append(f"永久{purchase_limit}")
            for period, label in PURCHASE_PERIOD_LABELS.items():
                period_limit = period_limits.get(period, 0)
                if period_limit > 0:
                    limit_parts.append(f"{label}{period_limit}")
            limit = " / ".join(limit_parts) if limit_parts else "无限制"
            item_labe = (
                item_name
                if mtype != 1
                else QQMessage.cmd(
                    f"{BotUtils.get_command_start()}购买 {shop_name} {item_name}",
                    item_name,
                )
            )
            resp += f"|{i}|{item_labe}|{shop.get_goods_coin_type_by_index(index)}|{shop.get_goods_price_by_index(index)}|{limit}|\n"
        resp += f"\n> 页数:{j} 商品总数:{i}/{num}"
        message.add_message(await am.md(resp))
        return message

    @staticmethod
    async def get_group_user_list(bot, group_id):
        member_list = await bot.get_group_member_list(group_id=group_id)
        members = []
        for member in member_list:
            user_id = str(member["user_id"])
            if lk_util.is_valid_user(user_id):
                members.append(f"{lk_util.get_name(user_id)}:{user_id}")
        message_list = PageMessage(
            members,
            header="本群用户列表:\n",
            footer="页数:{{page}} 用户总数:{{i}}/{{num}}",
        )
        return message_list

    @staticmethod
    def get_user_list():
        id_list = users.get_id_list()
        members = []
        for user_id in id_list:
            members.append(f"{lk_util.get_name(user_id)}:{user_id}")
        message_list = PageMessage(
            members,
            header="所有用户列表:\n",
            footer="页数:{{page}} 用户总数:{{i}}/{{num}}",
        )
        return message_list

    @classmethod
    async def get_rank(cls, rank_name: str):
        if rank_name == "经验":
            with users.sql.get_cursor() as cursor:
                r = cursor.execute(
                    "SELECT NAME, EXP FROM USERINFO ORDER BY EXP DESC LIMIT 10"
                )
                return f"经验排行榜:\n{'\n'.join(f'{i:02d}:{d[0]} - {user_level_manager.to_lvl(d[1])}级{user_level_manager.get_left_exp(d[1])}经验' for i, d in enumerate(r, 1))}"
        elif rank_name == "好感":
            with users.sql.get_cursor() as cursor:
                r = cursor.execute(
                    "SELECT NAME, LOVE FROM USERINFO ORDER BY LOVE DESC LIMIT 10"
                )
                return f"好感排行榜:\n{'\n'.join(f'{i:02d}:{d[0]} - {d[1]}好感' for i, d in enumerate(r, 1))}"
        elif rank_name == "ATRI币":
            with users.sql.get_cursor() as cursor:
                r = cursor.execute(
                    "SELECT NAME, MONEY FROM USERINFO ORDER BY MONEY DESC LIMIT 10"
                )
                return f"ATRI币排行榜:\n{'\n'.join(f'{i:02d}:{d[0]} - {d[1]}ATRI币' for i, d in enumerate(r, 1))}"
        else:
            return "没有指定的排行榜"
