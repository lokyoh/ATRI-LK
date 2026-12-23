"""lkfarm K2 / K3：种子商店每日幂等刷新与统一上架入口。"""

from datetime import date
from types import SimpleNamespace

from ATRI.system.lkfarm.system import crop as crop_module
from ATRI.system.lkfarm.system import fertilizer as fertilizer_module
from ATRI.system.lkfarm.system.farm_shop import get_farm_shop_info
from ATRI.system.lkfarm.system.season import Season


class _FakeShop:
    def __init__(self):
        self.goods = []
        self.info = ""

    def clear_goods(self):
        self.goods.clear()

    def add_goods(self, item_name, price):
        self.goods.append((item_name, price))

    def set_shop_info(self, shop_info):
        self.info = shop_info


class _FakeCrop:
    def __init__(self, season, seed_price, is_seed=False):
        self._season = season
        self._seed_price = seed_price
        self._is_seed = is_seed

    def growable(self, month):
        from ATRI.system.lkfarm.system.season import Month

        return Month(month).to_season() == self._season

    def get_seed_price(self):
        return self._seed_price

    def crop_is_seed(self):
        return self._is_seed


def test_get_farm_shop_info_accepts_month():
    assert "春季" in get_farm_shop_info(4)
    assert "冬季" in get_farm_shop_info(12)


def test_refresh_seed_shop_rebuilds_by_month_and_is_idempotent(monkeypatch):
    shop = _FakeShop()
    monkeypatch.setattr(crop_module, "farm_shop", shop)
    monkeypatch.setattr(
        fertilizer_module,
        "add_fertilizer_to_shop",
        lambda: shop.add_goods("肥料", 10),
    )
    monkeypatch.setattr(
        crop_module,
        "crop_data_list",
        {
            "胡萝卜": _FakeCrop(Season.SPRING, 10),
            "霜瓜": _FakeCrop(Season.WINTER, 20, is_seed=True),
            "无价种子": _FakeCrop(Season.SPRING, 0),
        },
    )

    assert crop_module.refresh_seed_shop(4) == 1
    assert shop.goods == [("肥料", 10), ("胡萝卜种子", 10)]
    assert "春季" in shop.info

    assert crop_module.refresh_seed_shop(4) == 1
    assert shop.goods == [("肥料", 10), ("胡萝卜种子", 10)]

    assert crop_module.refresh_seed_shop(12) == 1
    assert shop.goods == [("肥料", 10), ("霜瓜", 20)]
    assert "冬季" in shop.info


def test_daily_update_refreshes_seed_shop_every_day(monkeypatch):
    from ATRI.system.lkfarm import data_source

    calls = []

    class _FakeTable:
        def update(self, *args, **kwargs):
            pass

    class _FakeDb:
        def get_exist_table(self, name):
            assert name == "LKFARM"
            return _FakeTable()

        def disconnect(self):
            pass

    monkeypatch.setattr(data_source, "today", lambda: date(2026, 5, 2))
    monkeypatch.setattr(data_source, "DataBase", lambda name: _FakeDb())
    monkeypatch.setattr(
        data_source,
        "user_farm_datas",
        SimpleNamespace(weather=0, next_weather=1),
    )
    monkeypatch.setattr(data_source, "get_weather", lambda month, day, weather: 2)
    monkeypatch.setattr(
        data_source,
        "refresh_seed_shop",
        lambda month=None: calls.append(month) or 3,
    )

    data_source.lkfarm_farm_daily_update()

    assert calls == [5]
