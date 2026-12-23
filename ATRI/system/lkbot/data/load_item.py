from pathlib import Path

import yaml

from ATRI import RES_DIR
from ATRI.exceptions import str_traceback
from ATRI.log import log

from .item import Item, ItemType, items
from .item_func import ItemFuncs, ItemUsingFunc, item_funcs
from .shop import Shop, shops

ITEM_PATH = RES_DIR / "data" / "item"
SHOP_PATH = RES_DIR / "data" / "shop"


def dict_to_shop(data: dict) -> Shop:
    """将商店从字典转化为Item对象"""
    name = data.get("name", "")
    if name == "":
        raise RuntimeError("无效商店名称")
    return Shop(name, data.get("info", ""))


def dict_to_item(data: dict) -> Item:
    """将物品从字典转化为Item对象"""
    name = data.get("name", "")
    if name == "":
        raise RuntimeError("无效物品名称")
    return Item(
        name,
        ItemType(data.get("type", "其他")),
        data.get("info", ""),
        data.get("price", 0),
    )


def dict_to_funcs(data: dict) -> ItemFuncs:
    """将物品功能从字典转化为ItemFuncs对象"""
    _item_funcs = ItemFuncs()
    funcs = data.get("funcs", [])
    checks = data.get("checks", [])
    for func in funcs:
        name = func["name"]
        item_funcs.check_func(name)
        args = func.get("args", "")
        _item_funcs.funcs.append(ItemUsingFunc(name, args))
    for check in checks:
        name = check["name"]
        item_funcs.check_func(name, "check")
        args = check.get("args", "")
        _item_funcs.checks.append(ItemUsingFunc(name, args))
    return _item_funcs


def load_shops(shop_file: Path):
    """加载指定文件中的商店数据"""
    shops_data: dict = yaml.safe_load(shop_file.read_bytes())
    if shops_data is None:
        return
    for key in shops_data:
        try:
            data = shops_data[key]
            shop = dict_to_shop(data)
            shops.register(shop)
        except Exception as e:
            log.warning(f"{shop_file}-{key}无效商店配置:\n{str_traceback(e)}")


def _add_goods_from_config(item: Item, shop: Shop, shop_data: dict):
    shop.add_goods(
        item,
        shop_data["price"],
        shop_data["type"],
        shop_data.get("limit", 0),
        daily_limit=shop_data.get("daily_limit", 0),
        weekly_limit=shop_data.get("weekly_limit", 0),
        monthly_limit=shop_data.get("monthly_limit", 0),
        yearly_limit=shop_data.get("yearly_limit", 0),
    )


def load_items(item_file: Path):
    """加载指定文件中的物品数据"""
    items_data: dict = yaml.safe_load(item_file.read_bytes())
    if items_data is None:
        return
    for key in items_data:
        try:
            # 物品注册
            data = items_data[key]
            item = dict_to_item(data)
            # 功能注册(可选)
            func_data = data.get("func", None)
            if func_data:
                item.set_use_funcs(dict_to_funcs(func_data))
            items.register(item)
            # 商品注册(可选)
            shop_data = data.get("shop", None)
            if shop_data:
                shop_entries = [shop_data] if isinstance(shop_data, dict) else shop_data
                resolved_shops = []
                missing_shop = None
                for sd in shop_entries:
                    shop_name = sd.get("name")
                    shop = shops.get_shop_by_name(shop_name)
                    if shop is None:
                        missing_shop = shop_name
                        break
                    resolved_shops.append((shop, sd))
                if missing_shop is not None:
                    log.error(
                        f"物品 {item.get_item_name()} 引用了不存在的商店 {missing_shop}，"
                        "已标记为不可购买"
                    )
                else:
                    for shop, sd in resolved_shops:
                        _add_goods_from_config(item, shop, sd)
        except Exception as e:
            log.error(f"{item_file}-{key}无效物品配置:\n{str_traceback(e)}")


def _yaml_files(path: Path) -> list[Path]:
    return sorted(
        child
        for child in path.iterdir()
        if child.is_file() and child.suffix.lower() in {".yml", ".yaml"}
    )


def auto_load_items():
    """自动加载本地文件上的商店与物品数据"""
    for shop_file in _yaml_files(SHOP_PATH):
        load_shops(shop_file)
    for item_file in _yaml_files(ITEM_PATH):
        load_items(item_file)
