from ATRI.log import log

from .item import Item, items

PURCHASE_PERIOD_LABELS = {
    "daily": "每日",
    "weekly": "每周",
    "monthly": "每月",
    "yearly": "每年",
}
"""按用户累计的限购周期及展示文案。"""


class Shop:
    """商店"""

    def __init__(self, shop_name: str, shop_info: str = ""):
        self._name = shop_name
        self._info = shop_info
        self._goods_list = []
        self._goods_price = []
        self._goods_coin_type = []
        self._goods_limit = []
        self._goods_period_limits = []

    def add_goods(
        self,
        item_name: str | Item,
        price: int,
        coin_type: str = "ATRI币",
        limit: int = 0,
        daily_limit: int = 0,
        weekly_limit: int = 0,
        monthly_limit: int = 0,
        yearly_limit: int = 0,
    ):
        """
        添加商品:
        item_name: 物品名
        price: 价格
        coin_type: 货币类型
        limit: 每人永久累计购买数量上限
        daily_limit: 每人每日累计限购
        weekly_limit: 每人每周累计限购
        monthly_limit: 每人每月累计限购
        yearly_limit: 每人每年累计限购
        """
        if type(item_name) is Item:
            item_name = item_name.get_item_name()
        else:
            if not items.has_item(item_name):
                log.error(f"{self._name} 在添加物品时出现错误:物品 {item_name} 不存在")
                return self
        if price <= 0:
            log.error(
                f"{self._name} 在添加物品时出现错误:物品 {item_name} 的价格 {price} 非法"
            )
            return self
        if not (coin_type == "ATRI币" or items.has_item(coin_type)):
            log.error(
                f"{self._name} 在添加物品时出现错误:找不到物品 {item_name} 的货币类型 {coin_type}"
            )
            return self
        if limit < 0:
            log.error(
                f"{self._name} 在添加物品时出现错误:物品 {item_name} 的购买数量限制 {limit} 非法"
            )
            return self
        period_limits = {
            "daily": daily_limit,
            "weekly": weekly_limit,
            "monthly": monthly_limit,
            "yearly": yearly_limit,
        }
        for period, period_limit in period_limits.items():
            if period_limit < 0:
                log.error(
                    f"{self._name} 在添加物品时出现错误:物品 {item_name} 的"
                    f"{PURCHASE_PERIOD_LABELS[period]}限购 {period_limit} 非法"
                )
                return self
        self._goods_list.append(item_name)
        self._goods_price.append(price)
        self._goods_coin_type.append(coin_type)
        self._goods_limit.append(limit)
        self._goods_period_limits.append(period_limits)
        return self

    def get_shop_name(self) -> str:
        """获取商店名"""
        return self._name

    def get_goods_list(self) -> list:
        """获取商品列表"""
        return self._goods_list

    def get_goods_limit_by_index(self, index: int) -> int | None:
        """通过索引值获取物品购买数量限制"""
        if 0 <= index < len(self._goods_limit):
            return self._goods_limit[index]
        return None

    def get_goods_period_limits_by_index(self, index: int) -> dict[str, int] | None:
        """通过索引值获取物品按用户累计的周期限购"""
        if 0 <= index < len(self._goods_period_limits):
            return dict(self._goods_period_limits[index])
        return None

    def get_goods_index(self, item_name: str) -> int | None:
        """获取物品索引值，请在商品列表变动前使用"""
        if item_name in self._goods_list:
            return self._goods_list.index(item_name)
        return None

    def get_goods_price_by_index(self, index: int) -> int | None:
        """通过索引值获取物品价格"""
        if 0 <= index < len(self._goods_price):
            return self._goods_price[index]
        return None

    def get_goods_coin_type_by_index(self, index: int) -> str | None:
        """通过索引值获取物品购买货币类型"""
        if 0 <= index < len(self._goods_coin_type):
            return self._goods_coin_type[index]
        return None

    def has_goods(self, item_name: str) -> bool:
        """检查商店是否拥有指定物品"""
        return item_name in self._goods_list

    def clear_goods(self):
        """清空商店"""
        self._goods_list.clear()
        self._goods_price.clear()
        self._goods_coin_type.clear()
        self._goods_limit.clear()
        self._goods_period_limits.clear()

    def get_shop_info(self) -> str:
        """获取商店简介"""
        return self._info

    def set_shop_info(self, shop_info: str):
        """设置商店简介"""
        self._info = shop_info


class ShopRegister:
    """商店注册器"""

    def __init__(self):
        self._shop_names = []
        self._shop_list = []

    def register(self, shop: Shop):
        """将指定商店注册进去"""
        self._shop_names.append(shop.get_shop_name())
        self._shop_list.append(shop)

    def get_shop_by_name(self, shop_name: str) -> Shop | None:
        """通过商店名获取Shop对象"""
        if shop_name in self._shop_names:
            return self._shop_list[self._shop_names.index(shop_name)]
        return None

    def has_shop(self, shop_name: str):
        """检查是否拥有指定商店"""
        return shop_name in self._shop_names

    def get_shop_names(self) -> list:
        """获取商店名列表"""
        return self._shop_names

    def shops_clear(self):
        """清空注册的商店"""
        self._shop_names.clear()
        self._shop_list.clear()


shops = ShopRegister()
"""所有商店数据"""
