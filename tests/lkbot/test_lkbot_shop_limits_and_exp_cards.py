import pytest

from ATRI.system.lkbot import util as lkbot_util
from ATRI.system.lkbot.data import load_item
from ATRI.system.lkbot.data.item import Item, ItemRegister
from ATRI.system.lkbot.data.item_func import (
    ItemFuncs,
    ItemUsingFunc,
    register_core_func,
)
from ATRI.system.lkbot.data.shop import Shop, ShopRegister
from ATRI.system.lkbot.data.user import UserData


@pytest.fixture(autouse=True)
def _ensure_core_funcs():
    register_core_func()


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


def _card(
    name: str,
    kind: str,
    *,
    with_check: bool = True,
) -> Item:
    check_name = "exp_mul_check" if kind == "exp" else "love_mul_check"
    func_name = "exp_mul" if kind == "exp" else "love_mul"
    args = {"multiplier": 200, "times": 1}
    checks = [ItemUsingFunc(check_name, {"multiplier": 200})] if with_check else []
    funcs = [ItemUsingFunc(func_name, args)]
    return Item(
        name,
        using_funcs=ItemFuncs(checks=checks, funcs=funcs),
    )


def _buy(monkeypatch, shop: Shop, user: UserData, item_name: str, num: int) -> str:
    monkeypatch.setattr(lkbot_util, "shops", _ShopRegistry(shop))
    return lkbot_util.lk_util.buy_item_func(user, shop.get_shop_name(), item_name, num)


def test_limit_is_permanent_cumulative_cap(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 50, "ATRI币", limit=2)
    user = _new_user()
    user.money = 500

    assert "购买 测试商品*1 成功" in _buy(monkeypatch, shop, user, "测试商品", 1)
    assert "购买 测试商品*1 成功" in _buy(monkeypatch, shop, user, "测试商品", 1)
    msg = _buy(monkeypatch, shop, user, "测试商品", 1)

    assert "永久限购 2 个" in msg
    assert "你已购买 2 个" in msg
    assert "无法继续购买" in msg
    assert user.money == 400
    assert user.backpack.get_item_stack("测试商品").meta.num == 2


def test_limit_rejects_purchase_over_remaining_quota(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 50, "ATRI币", limit=2)
    user = _new_user()
    user.money = 500

    assert "购买 测试商品*1 成功" in _buy(monkeypatch, shop, user, "测试商品", 1)
    msg = _buy(monkeypatch, shop, user, "测试商品", 2)

    assert "永久限购 2 个" in msg
    assert "你已购买 1 个" in msg
    assert "本次最多还能购买 1 个" in msg
    assert user.money == 450
    assert user.backpack.get_item_stack("测试商品").meta.num == 1


def test_limit_allows_purchase_at_limit(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 50, "ATRI币", limit=2)
    user = _new_user()
    user.money = 500

    msg = _buy(monkeypatch, shop, user, "测试商品", 2)

    assert "购买 测试商品*2 成功" in msg
    assert user.money == 400
    assert user.backpack.get_item_stack("测试商品").meta.num == 2


def test_zero_limit_means_unlimited(monkeypatch):
    shop = Shop("无限商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币", limit=0)
    user = _new_user()
    user.money = 100

    msg = _buy(monkeypatch, shop, user, "测试商品", 5)

    assert "购买 测试商品*5 成功" in msg
    assert user.money == 50
    assert user.backpack.get_item_stack("测试商品").meta.num == 5


def test_buy_reports_unknown_shop_and_item(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 50, "ATRI币", limit=2)
    user = _new_user()
    monkeypatch.setattr(lkbot_util, "shops", _ShopRegistry(shop))

    assert "找不到商店" in lkbot_util.lk_util.buy_item_func(
        user, "不存在的商店", "测试商品", 1
    )
    assert "找不到商品" in lkbot_util.lk_util.buy_item_func(
        user, "限购商店", "不存在商品", 1
    )


def test_loader_reads_limit_from_dict_and_list_shop_entries(tmp_path, monkeypatch):
    new_items = ItemRegister()
    new_shops = ShopRegister()
    monkeypatch.setattr(load_item, "items", new_items)
    monkeypatch.setattr(load_item, "shops", new_shops)

    shop_file = tmp_path / "shops.yml"
    shop_file.write_text(
        '限购商店:\n  name: "限购商店"\n  info: "测试"\n',
        encoding="utf-8",
    )
    item_file = tmp_path / "items.yml"
    item_file.write_text(
        """
字典商品:
  name: "字典商品"
  type: "道具"
  shop:
    name: "限购商店"
    price: 50
    type: "ATRI币"
    limit: 2
列表商品:
  name: "列表商品"
  type: "道具"
  shop:
    - name: "限购商店"
      price: 60
      type: "ATRI币"
      limit: 1
无限制商品:
  name: "无限制商品"
  type: "道具"
  shop:
    - name: "限购商店"
      price: 70
      type: "ATRI币"
""".lstrip(),
        encoding="utf-8",
    )

    load_item.load_shops(shop_file)
    load_item.load_items(item_file)

    shop = new_shops.get_shop_by_name("限购商店")
    assert shop is not None
    assert shop.get_goods_limit_by_index(shop.get_goods_index("字典商品")) == 2
    assert shop.get_goods_limit_by_index(shop.get_goods_index("列表商品")) == 1
    assert shop.get_goods_limit_by_index(shop.get_goods_index("无限制商品")) == 0


def test_exp_mul_change_checks_exp_mul_not_love_mul():
    user = _new_user()
    user.exp_mul = 150
    user.exp_mul_count = 1
    user.love_mul = 200

    assert user.exp_mul_change(200, 1) is False
    assert user.exp_mul == 150
    assert user.exp_mul_count == 1


def test_exp_card_stacks_same_multiplier_when_love_mul_differs():
    user = _new_user()
    user.exp_mul = 200
    user.exp_mul_count = 1
    user.love_mul = 300
    user.love_mul_count = 1
    user.backpack.set_item("经验卡", 1)
    item = _card("经验卡", "exp")

    msg = item.use_item(user).done()

    assert "获得经验*200%1次" in msg
    assert "共2次" in msg
    assert user.exp_mul == 200
    assert user.exp_mul_count == 2
    assert not user.backpack.bp_has_item("经验卡")


def test_exp_card_does_not_consume_when_effect_rejects_conflict():
    user = _new_user()
    user.exp_mul = 150
    user.exp_mul_count = 1
    user.backpack.set_item("经验卡", 1)
    item = _card("经验卡", "exp", with_check=False)

    msg = item.use_item(user).done()

    assert "已经存在不同值的经验加成" in msg
    assert "获得经验" not in msg
    assert user.exp_mul == 150
    assert user.exp_mul_count == 1
    assert user.backpack.get_item_stack("经验卡").meta.num == 1


def test_love_card_does_not_consume_when_effect_rejects_conflict():
    user = _new_user()
    user.love_mul = 150
    user.love_mul_count = 1
    user.backpack.set_item("好感卡", 1)
    item = _card("好感卡", "love", with_check=False)

    msg = item.use_item(user).done()

    assert "已经存在不同值的好感加成" in msg
    assert "获得好感" not in msg
    assert user.love_mul == 150
    assert user.love_mul_count == 1
    assert user.backpack.get_item_stack("好感卡").meta.num == 1
