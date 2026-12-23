from pathlib import Path

import pytest

from ATRI.system.lkbot import util as lkbot_util
from ATRI.system.lkbot.data import load_item
from ATRI.system.lkbot.data import shop as shop_module
from ATRI.system.lkbot.data import user as user_module
from ATRI.system.lkbot.data.item import Item, ItemRegister
from ATRI.system.lkbot.data.item_func import ItemFuncs
from ATRI.system.lkbot.data.shop import Shop, ShopRegister
from ATRI.system.lkbot.data.user import UserData


class _ShopRegistry:
    def __init__(self, shop: Shop):
        self._shop = shop

    def get_shop_by_name(self, shop_name: str):
        if shop_name == self._shop.get_shop_name():
            return self._shop
        return None


def _new_user(user_id: str = "test-user") -> UserData:
    user = UserData((user_id, "测试用户"), 1)
    user.id = user_id
    user.name = "测试用户"
    return user


def _buy(monkeypatch, shop: Shop, user: UserData, item_name: str, num: int) -> str:
    monkeypatch.setattr(lkbot_util, "shops", _ShopRegistry(shop))
    return lkbot_util.lk_util.buy_item_func(user, shop.get_shop_name(), item_name, num)


@pytest.mark.parametrize("bad_num", [0, -1, -2, True, 1.5, "1"])
def test_buy_item_func_rejects_invalid_num(monkeypatch, bad_num):
    shop = Shop("测试商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币")
    user = _new_user()
    user.money = 100

    with pytest.raises(ValueError, match="数量错误"):
        _buy(monkeypatch, shop, user, "测试商品", bad_num)

    assert user.money == 100
    assert not user.backpack.bp_has_item("测试商品")


@pytest.mark.parametrize("bad_num", [0, -2, True, 1.5, "1"])
def test_sell_item_func_rejects_invalid_num(monkeypatch, bad_num):
    registry = ItemRegister()
    registry.register(Item("可回收", item_price=5))
    monkeypatch.setattr(lkbot_util, "items", registry)
    user = _new_user()
    user.backpack.set_item("可回收", 2)

    with pytest.raises(ValueError, match="数量错误"):
        lkbot_util.lk_util.sell_item_func(user, "可回收", bad_num)

    assert user.money == 0
    assert user.backpack.get_item_stack("可回收").meta.num == 2


@pytest.mark.parametrize("bad_num", [0, -2, True, 1.5, "1"])
def test_use_item_func_rejects_invalid_num(monkeypatch, bad_num):
    registry = ItemRegister()
    registry.register(Item("可用物品", using_funcs=ItemFuncs()))
    monkeypatch.setattr(lkbot_util, "items", registry)
    user = _new_user()
    user.backpack.set_item("可用物品", 2)

    with pytest.raises(ValueError, match="数量错误"):
        lkbot_util.lk_util.use_item_func(user, "可用物品", bad_num)

    assert user.backpack.get_item_stack("可用物品").meta.num == 2


def test_sell_item_func_all_sells_everything(monkeypatch):
    registry = ItemRegister()
    registry.register(Item("可回收", item_price=5))
    monkeypatch.setattr(lkbot_util, "items", registry)
    user = _new_user()
    user.backpack.set_item("可回收", 3)

    msg = lkbot_util.lk_util.sell_item_func(user, "可回收", -1)

    assert "回收 可回收*3 成功" in msg
    assert user.money == 15
    assert not user.backpack.bp_has_item("可回收")


def test_use_item_func_all_uses_everything(monkeypatch):
    registry = ItemRegister()
    registry.register(Item("可用物品", using_funcs=ItemFuncs()))
    monkeypatch.setattr(lkbot_util, "items", registry)
    user = _new_user()
    user.backpack.set_item("可用物品", 3)

    used, _ = lkbot_util.lk_util.use_item_func(user, "可用物品", -1)

    assert used is True
    assert not user.backpack.bp_has_item("可用物品")


def test_buy_rolls_back_atri_coin_when_item_add_fails(monkeypatch):
    shop = Shop("测试商店")
    shop.add_goods(Item("测试商品"), 50, "ATRI币", limit=2)
    user = _new_user()
    user.money = 500
    original_change = lkbot_util.lk_util.item_change_func

    def failing_change(user_data, item_name, num):
        if item_name == "测试商品":
            return False
        return original_change(user_data, item_name, num)

    monkeypatch.setattr(lkbot_util.lk_util, "item_change_func", failing_change)
    msg = _buy(monkeypatch, shop, user, "测试商品", 2)

    assert "失败" in msg
    assert user.money == 500
    assert not user.backpack.bp_has_item("测试商品")
    assert user.purchase_limits == {}


def test_buy_rolls_back_item_currency_when_item_add_fails(monkeypatch):
    registry = ItemRegister()
    registry.register(Item("测试币", item_price=1))
    registry.register(Item("测试商品", item_price=1))
    monkeypatch.setattr(lkbot_util, "items", registry)
    monkeypatch.setattr(shop_module, "items", registry)
    shop = Shop("测试商店")
    shop.add_goods(Item("测试商品"), 2, "测试币")
    user = _new_user()
    user.backpack.set_item("测试币", 5)
    original_change = lkbot_util.lk_util.item_change_func

    def failing_change(user_data, item_name, num):
        if item_name == "测试商品":
            return False
        return original_change(user_data, item_name, num)

    monkeypatch.setattr(lkbot_util.lk_util, "item_change_func", failing_change)
    msg = _buy(monkeypatch, shop, user, "测试商品", 2)

    assert "失败" in msg
    assert user.backpack.get_item_stack("测试币").meta.num == 5
    assert not user.backpack.bp_has_item("测试商品")
    assert user.purchase_limits == {}


def test_load_items_reports_unknown_shop_and_skips_all_listings(tmp_path, monkeypatch):
    registry = ItemRegister()
    shop_registry = ShopRegister()
    valid_shop = Shop("存在商店")
    shop_registry.register(valid_shop)
    errors = []

    class _FakeLog:
        def error(self, message):
            errors.append(message)

    monkeypatch.setattr(load_item, "items", registry)
    monkeypatch.setattr(load_item, "shops", shop_registry)
    monkeypatch.setattr(load_item, "log", _FakeLog())
    item_file = tmp_path / "items.yml"
    item_file.write_text(
        """
坏商品:
  name: "坏商品"
  type: "道具"
  shop:
    - name: "存在商店"
      price: 10
      type: "ATRI币"
    - name: "不存在的商店"
      price: 10
      type: "ATRI币"
""".lstrip(),
        encoding="utf-8",
    )

    load_item.load_items(item_file)

    assert registry.has_item("坏商品")
    assert not valid_shop.has_goods("坏商品")
    assert len(errors) == 1
    assert "物品 坏商品 引用了不存在的商店 不存在的商店" in errors[0]
    assert "不可购买" in errors[0]
    assert "无效物品配置" not in errors[0]


def test_load_items_dict_entry_unknown_shop_is_explicit(tmp_path, monkeypatch):
    registry = ItemRegister()
    shop_registry = ShopRegister()
    errors = []

    class _FakeLog:
        def error(self, message):
            errors.append(message)

    monkeypatch.setattr(load_item, "items", registry)
    monkeypatch.setattr(load_item, "shops", shop_registry)
    monkeypatch.setattr(load_item, "log", _FakeLog())
    item_file = tmp_path / "items.yml"
    item_file.write_text(
        """
单店商品:
  name: "单店商品"
  type: "道具"
  shop:
    name: "丢失商店"
    price: 10
    type: "ATRI币"
""".lstrip(),
        encoding="utf-8",
    )

    load_item.load_items(item_file)

    assert registry.has_item("单店商品")
    assert len(errors) == 1
    assert "物品 单店商品 引用了不存在的商店 丢失商店" in errors[0]


def test_item_num_change_logs_delta_and_new_total(monkeypatch):
    messages = []

    class _FakeLog:
        def debug(self, message):
            messages.append(message)

    monkeypatch.setattr(user_module, "log", _FakeLog())
    user = _new_user()
    user.backpack.set_item("测试物品", 3)

    assert user.item_num_change("测试物品", 2) is True
    assert any("数量变化2,现值5" in message for message in messages)

    messages.clear()
    assert user.item_num_change("测试物品", -6) is False
    assert messages == []


def test_auto_load_items_reads_sorted_yaml_files_only(tmp_path, monkeypatch):
    item_dir = tmp_path / "item"
    shop_dir = tmp_path / "shop"
    item_dir.mkdir()
    shop_dir.mkdir()
    for name in ("b.yml", "a.yaml", "ignore.txt"):
        (item_dir / name).write_text("", encoding="utf-8")
    for name in ("b.yml", "a.yaml", "ignore.txt"):
        (shop_dir / name).write_text("", encoding="utf-8")
    (item_dir / "nested.yml").mkdir()
    (shop_dir / "nested.yml").mkdir()
    loaded_shops = []
    loaded_items = []
    monkeypatch.setattr(load_item, "ITEM_PATH", item_dir)
    monkeypatch.setattr(load_item, "SHOP_PATH", shop_dir)
    monkeypatch.setattr(
        load_item, "load_shops", lambda path: loaded_shops.append(path.name)
    )
    monkeypatch.setattr(
        load_item, "load_items", lambda path: loaded_items.append(path.name)
    )

    load_item.auto_load_items()

    assert loaded_shops == ["a.yaml", "b.yml"]
    assert loaded_items == ["a.yaml", "b.yml"]
    assert Path(item_dir / "ignore.txt").is_file()
    assert Path(shop_dir / "ignore.txt").is_file()
