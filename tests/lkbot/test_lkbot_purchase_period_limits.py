import json
import sqlite3
from datetime import datetime

import pytest

from ATRI.system.lkbot import util as lkbot_util
from ATRI.system.lkbot.data import load_item
from ATRI.system.lkbot.data.item import Item, ItemRegister
from ATRI.system.lkbot.data.shop import Shop, ShopRegister
from ATRI.system.lkbot.data.user import (
    UserData,
    migrate_userinfo_table,
    purchase_period_key,
)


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


def test_shop_stores_period_limits_and_rejects_negative():
    shop = Shop("限购商店")
    shop.add_goods(
        Item("测试商品"),
        10,
        "ATRI币",
        limit=2,
        daily_limit=3,
        weekly_limit=7,
        monthly_limit=20,
        yearly_limit=100,
    )
    assert shop.get_goods_period_limits_by_index(0) == {
        "daily": 3,
        "weekly": 7,
        "monthly": 20,
        "yearly": 100,
    }

    broken = Shop("坏商店")
    broken.add_goods(Item("测试商品"), 10, "ATRI币", daily_limit=-1)
    assert not broken.has_goods("测试商品")


def test_loader_reads_period_limits_for_dict_and_list_entries(tmp_path, monkeypatch):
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
    daily_limit: 2
    weekly_limit: 5
    monthly_limit: 10
    yearly_limit: 20
列表商品:
  name: "列表商品"
  type: "道具"
  shop:
    - name: "限购商店"
      price: 60
      type: "ATRI币"
      daily_limit: 1
      weekly_limit: 3
      monthly_limit: 6
      yearly_limit: 12
""".lstrip(),
        encoding="utf-8",
    )

    load_item.load_shops(shop_file)
    load_item.load_items(item_file)

    shop = new_shops.get_shop_by_name("限购商店")
    assert shop is not None
    assert shop.get_goods_period_limits_by_index(shop.get_goods_index("字典商品")) == {
        "daily": 2,
        "weekly": 5,
        "monthly": 10,
        "yearly": 20,
    }
    assert shop.get_goods_period_limits_by_index(shop.get_goods_index("列表商品")) == {
        "daily": 1,
        "weekly": 3,
        "monthly": 6,
        "yearly": 12,
    }


def test_daily_limit_is_per_user_and_accumulates(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币", daily_limit=3)
    key = lkbot_util._purchase_limit_key("限购商店", "测试商品")
    user = _new_user("u1")
    user.money = 1000
    other = _new_user("u2")
    other.money = 1000

    msg = _buy(monkeypatch, shop, user, "测试商品", 2)
    assert "购买 测试商品*2 成功" in msg
    assert user.money == 980
    assert user.get_purchase_count(key, "daily") == 2

    msg = _buy(monkeypatch, shop, user, "测试商品", 2)
    assert "每日限购 3 个" in msg
    assert "已购买 2 个" in msg
    assert "本次最多还能购买 1 个" in msg
    assert user.money == 980
    assert user.backpack.get_item_stack("测试商品").meta.num == 2

    msg = _buy(monkeypatch, shop, user, "测试商品", 1)
    assert "成功" in msg
    assert user.money == 970
    assert user.get_purchase_count(key, "daily") == 3

    msg = _buy(monkeypatch, shop, user, "测试商品", 1)
    assert "请下个周期再来" in msg
    assert user.money == 970

    msg = _buy(monkeypatch, shop, other, "测试商品", 2)
    assert "成功" in msg
    assert other.money == 980
    assert other.get_purchase_count(key, "daily") == 2


def test_failed_purchase_does_not_consume_period_quota(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币", daily_limit=2)
    key = lkbot_util._purchase_limit_key("限购商店", "测试商品")
    user = _new_user()
    user.money = 5

    msg = _buy(monkeypatch, shop, user, "测试商品", 1)
    assert "ATRI币不足" in msg
    assert user.money == 5
    assert user.get_purchase_count(key, "daily") == 0

    user.money = 20
    msg = _buy(monkeypatch, shop, user, "测试商品", 2)
    assert "成功" in msg
    assert user.get_purchase_count(key, "daily") == 2


def test_permanent_counter_never_resets():
    user = _new_user()
    key = "shop:item"
    user.record_purchase(key, ["permanent", "daily"], 2, now=datetime(2026, 12, 22, 1))
    assert user.get_purchase_count(key, "permanent", now=datetime(2030, 1, 1)) == 2
    assert user.get_purchase_count(key, "daily", now=datetime(2030, 1, 1)) == 0


def test_permanent_limit_and_period_limit_are_both_checked(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币", limit=3, daily_limit=2)
    key = lkbot_util._purchase_limit_key("限购商店", "测试商品")
    user = _new_user()
    user.money = 1000

    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 2)
    user.purchase_limits[key]["daily"]["period"] = "old-day"
    msg = _buy(monkeypatch, shop, user, "测试商品", 2)
    assert "永久限购 3 个" in msg
    assert "本次最多还能购买 1 个" in msg
    assert user.get_purchase_count(key, "permanent") == 2

    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 1)
    assert user.get_purchase_count(key, "permanent") == 3
    assert user.get_purchase_count(key, "daily") == 1


def test_multiple_period_limits_are_checked_together(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币", daily_limit=5, weekly_limit=7)
    key = lkbot_util._purchase_limit_key("限购商店", "测试商品")
    user = _new_user()
    user.money = 1000

    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 5)

    user.purchase_limits[key]["daily"]["period"] = "old-day"
    msg = _buy(monkeypatch, shop, user, "测试商品", 3)
    assert "每周限购 7 个" in msg
    assert "本次最多还能购买 2 个" in msg
    assert user.money == 950

    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 2)
    assert user.get_purchase_count(key, "weekly") == 7

    user.purchase_limits[key]["weekly"]["period"] = "old-week"
    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 3)
    assert user.get_purchase_count(key, "daily") == 5
    assert user.get_purchase_count(key, "weekly") == 3


def test_daily_limit_resets_after_stored_period_changes(monkeypatch):
    shop = Shop("限购商店")
    shop.add_goods(Item("测试商品"), 10, "ATRI币", daily_limit=1)
    key = lkbot_util._purchase_limit_key("限购商店", "测试商品")
    user = _new_user()
    user.money = 100

    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 1)
    assert "请下个周期再来" in _buy(monkeypatch, shop, user, "测试商品", 1)

    user.purchase_limits[key]["daily"]["period"] = "1999-01-01"
    assert "成功" in _buy(monkeypatch, shop, user, "测试商品", 1)
    assert user.money == 80


@pytest.mark.parametrize(
    ("period", "same", "next_period"),
    [
        ("daily", datetime(2026, 12, 21, 12), datetime(2026, 12, 22, 0, 1)),
        ("weekly", datetime(2026, 12, 20, 12), datetime(2026, 12, 21, 0, 1)),
        ("monthly", datetime(2026, 12, 31, 12), datetime(2027, 1, 1, 0, 1)),
        ("yearly", datetime(2026, 12, 31, 12), datetime(2027, 1, 1, 0, 1)),
    ],
)
def test_period_counters_reset_on_period_boundary(period, same, next_period):
    user = _new_user()
    key = "shop:item"
    user.record_purchase(key, [period], 2, now=same)
    assert user.get_purchase_count(key, period, now=same) == 2
    assert user.get_purchase_count(key, period, now=next_period) == 0


def test_period_key_format():
    assert purchase_period_key("daily", datetime(2026, 12, 22, 1)) == "2026-12-22"
    assert purchase_period_key("weekly", datetime(2026, 12, 21, 1)) == "2026-W52"
    assert purchase_period_key("monthly", datetime(2026, 12, 22, 1)) == "2026-12"
    assert purchase_period_key("yearly", datetime(2026, 12, 22, 1)) == "2026"
    with pytest.raises(ValueError):
        purchase_period_key("hourly", datetime(2026, 12, 22, 1))


def test_user_data_roundtrips_purchase_limits_from_row():
    user = _new_user()
    user.record_purchase(
        "shop:item", ["permanent", "daily"], 2, now=datetime(2026, 12, 22, 1)
    )
    payload = json.dumps(user.purchase_limits, ensure_ascii=False)
    row = (
        "u1",
        "测试用户",
        0,
        0,
        "2000-01-01",
        0,
        "{}",
        0,
        100,
        0,
        100,
        0,
        payload,
    )
    loaded = UserData(row, 0)
    assert (
        loaded.get_purchase_count("shop:item", "daily", now=datetime(2026, 12, 22, 2))
        == 2
    )
    assert loaded.get_purchase_count("shop:item", "permanent") == 2


def test_user_info_migration_from_v2_adds_purchase_limits():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE USERINFO (
            ID TEXT PRIMARY KEY,
            NAME TEXT NOT NULL,
            EXP INTEGER DEFAULT 0,
            MONEY INTEGER DEFAULT 0,
            LASTSIGN TEXT DEFAULT '2000-01-01',
            SIGNDAYS INTEGER DEFAULT 0,
            BACKPACK TEXT DEFAULT '{}',
            LOVE INTEGER DEFAULT 0,
            EXPMUL INTEGER DEFAULT 100,
            EXPMULCOUNT INTEGER DEFAULT 0,
            LOVEMUL INTEGER DEFAULT 100,
            LOVEMULCOUNT INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        "INSERT INTO USERINFO (ID, NAME, MONEY) VALUES ('u1', '测试用户', 123)"
    )

    migrate_userinfo_table(conn, 2)

    columns = [row[1] for row in conn.execute("PRAGMA table_info(USERINFO)")]
    assert "PURCHASE_LIMITS" in columns
    row = conn.execute(
        "SELECT NAME, MONEY, PURCHASE_LIMITS FROM USERINFO WHERE ID = 'u1'"
    ).fetchone()
    assert row == ("测试用户", 123, "{}")


def test_user_info_migration_from_v0_rebuilds_table_with_purchase_limits():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE USERINFO (
            ID TEXT PRIMARY KEY,
            NAME TEXT NOT NULL,
            EXP INTEGER DEFAULT 0,
            MONEY INTEGER DEFAULT 0,
            LASTSIGN TEXT DEFAULT '2000-01-01',
            SIGNDAYS INTEGER DEFAULT 0,
            BACKPACK TEXT DEFAULT '{}',
            LOVE INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        "INSERT INTO USERINFO (ID, NAME, MONEY) VALUES ('u1', '测试用户', 123)"
    )

    migrate_userinfo_table(conn, 0)

    columns = [row[1] for row in conn.execute("PRAGMA table_info(USERINFO)")]
    assert {
        "EXPMUL",
        "EXPMULCOUNT",
        "LOVEMUL",
        "LOVEMULCOUNT",
        "PURCHASE_LIMITS",
    } <= set(columns)
    row = conn.execute(
        "SELECT NAME, MONEY, PURCHASE_LIMITS FROM USERINFO WHERE ID = 'u1'"
    ).fetchone()
    assert row == ("测试用户", 123, "{}")
