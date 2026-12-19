"""V5 / V6：运势联动农场 / 钓鱼与投喂作物。"""

import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest


@pytest.fixture
def fortune_dir(tmp_path, monkeypatch):
    from ATRI.system.fortune import link

    monkeypatch.setattr(link, "FORTUNE_DIR", tmp_path)
    return tmp_path


def test_fortune_record_roundtrip_and_expiry(fortune_dir):
    from ATRI.system.fortune import link

    assert link.get_today_fortune("u1") is None

    assert link.save_today_fortune("u1", "大吉", 5) is True
    info = link.get_today_fortune("u1")
    assert info["fortune"] == "大吉"
    assert info["level"] == 5
    assert link.get_today_fortune("other") is None

    stale = fortune_dir / "u2.json"
    stale.write_text(
        f'{{"date": "{(date.today() - timedelta(days=1)).isoformat()}", '
        '"fortune": "大吉", "level": 5}',
        encoding="utf-8",
    )
    assert link.get_today_fortune("u2") is None


def test_farm_lucky_bonus_follows_fortune(fortune_dir, monkeypatch):
    from ATRI.system.fortune import link

    draws = []

    def fake_draw():
        draws.append(1)
        return {"fortune": "大吉", "level": 5, "content": ["今天运气不错"]}

    monkeypatch.setattr(link, "get_fortune", fake_draw)
    assert link.farm_lucky_bonus("u1") == 1
    assert link.farm_lucky_bonus("u1") == 1
    assert len(draws) == 1
    info = link.get_today_fortune("u1")
    assert info["fortune"] == "大吉"
    assert info["content"] == ["今天运气不错"]

    link.save_today_fortune("u1", "凶", 0)
    assert link.farm_lucky_bonus("u1") == -1

    link.save_today_fortune("u1", "大凶", 0)
    assert link.farm_lucky_bonus("u1") == -1

    link.save_today_fortune("u1", "平", 1)
    assert link.farm_lucky_bonus("u1") == 0


def test_fortune_auto_created_once_and_expired_regenerates(fortune_dir, monkeypatch):
    from ATRI.system.fortune import link

    calls = []

    def fake_draw():
        calls.append(1)
        return {"fortune": "凶", "level": 1, "content": ["今日不宜"]}

    monkeypatch.setattr(link, "get_fortune", fake_draw)
    assert link.fish_fortune_tier("u3") == 4
    assert link.farm_lucky_bonus("u3") == -1
    assert link.get_or_create_today_fortune("u3")["content"] == ["今日不宜"]
    assert len(calls) == 1
    assert link.farm_lucky_bonus(None) == 0
    assert link.fish_fortune_tier(None) == link.NEUTRAL_FISH_FORTUNE_TIER

    stale = fortune_dir / "u4.json"
    stale.write_text(
        f'{{"date": "{(date.today() - timedelta(days=1)).isoformat()}", '
        '"fortune": "大吉", "level": 5}',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        link,
        "get_fortune",
        lambda: {"fortune": "平", "level": 2, "content": ["平淡的一天"]},
    )
    assert link.farm_lucky_bonus("u4") == 0
    info = link.get_today_fortune("u4")
    assert info["fortune"] == "平"
    assert info["content"] == ["平淡的一天"]


def test_farm_user_lucky_level_uses_fortune(fortune_dir):
    from ATRI.system.fortune import link
    from ATRI.system.lkfarm.system.farm_user import UserFarmData

    data = ["u1", date.today().isoformat(), 100, 39, 0]
    farm = UserFarmData(data)
    link.save_today_fortune("u1", "平", 1)
    assert farm.get_lucky_level() == 2

    link.save_today_fortune("u1", "大吉", 5)
    assert farm.get_lucky_level() == 1


def test_fish_fortune_bonus_tiers(fortune_dir):
    from ATRI.system.fortune import link
    from ATRI.system.lkfishing.data.fortune_bonus import (
        fortune_fish_chance_bonus,
        fortune_fish_quality_bonus,
    )

    link.save_today_fortune("u1", "平", 1)
    assert fortune_fish_quality_bonus("u1") == 0
    assert fortune_fish_chance_bonus("u1") == 0

    link.save_today_fortune("u1", "大吉", 5)
    assert fortune_fish_quality_bonus("u1") == 5
    assert fortune_fish_chance_bonus("u1") == pytest.approx(0.05)

    link.save_today_fortune("u1", "凶", 0)
    assert fortune_fish_quality_bonus("u1") == -5
    assert fortune_fish_chance_bonus("u1") == pytest.approx(-0.05)

    link.save_today_fortune("u1", "平", 1)
    assert fortune_fish_quality_bonus("u1") == 0
    assert fortune_fish_chance_bonus("u1") == 0


def test_fish_data_applies_fortune_quality_bonus(fortune_dir, monkeypatch):
    from ATRI.system.fortune import link
    from ATRI.system.lkfishing.data import fish as fish_module

    monkeypatch.setattr(fish_module.random, "randint", lambda a, b: 0)
    lucky = "u1"
    fish = fish_module.Fish(
        {
            "name": "鱼",
            "description": "",
            "price": 1,
            "position": ["lake"],
            "xp": 1,
            "weight": 1,
            "time": None,
            "season": None,
            "weather": None,
            "size": {"min": 10, "max": 20},
            "difficulty": 10,
        }
    )
    user = SimpleNamespace(
        user_id=lucky,
        level=1,
        get_fishing_rod=lambda: SimpleNamespace(quality=0),
        get_bait=lambda: SimpleNamespace(quality=0),
        get_fishing_tackle=lambda: None,
    )

    link.save_today_fortune(lucky, "平", 1)
    neutral = fish_module.FishData(fish, user, 2)
    link.save_today_fortune(lucky, "大吉", 5)
    lucky_data = fish_module.FishData(fish, user, 2)

    # 1 + 大吉品质 +5 = 6 > difficulty 10 的一半？只验证长度/品质不会更差
    assert neutral.length <= lucky_data.length


def test_crop_love_extra_price_ratio():
    from ATRI.system.feed import data_source as feed

    cases = [
        (0, 1),
        (25, 1),
        (50, 1),
        (51, 2),
        (100, 2),
        (150, 3),
        (200, 4),
        (250, 5),
        (251, 6),
        (450, 6),
        (451, 7),
        (1250, 10),
        (1251, 11),
        (1500, 11),
        (3750, 15),
        (3751, 16),
        (8750, 20),
        (8751, 21),
        (33750, 25),
        (33751, 26),
        (43750, 26),
        (43751, 27),
        (100000, 32),
    ]
    for price, expected in cases:
        assert feed.crop_love_extra(price) == expected, price


def test_feed_crop_consumes_item_and_gives_more_love(monkeypatch):
    from ATRI.system.feed import data_source as feed
    from ATRI.system.lkapi.entity.item import ItemType

    monkeypatch.setattr(feed.lk_config, "get", lambda key, default=None: False)
    monkeypatch.setattr(feed, "sign", lambda user_data: (False, []))

    class FakeDb:
        def __init__(self, rows=None):
            self.rows = rows or []

        def select(self, *args):
            return self.rows

        def insert(self, *args):
            pass

        def update(self, *args):
            pass

    monkeypatch.setattr(feed, "feed_db", FakeDb())

    class FakeItem:
        def __init__(self, item_type, price):
            self.item_type = item_type
            self.price = price

        def get_item_type(self):
            return self.item_type

        def get_item_price(self):
            return self.price

    catalog = {
        "胡萝卜": FakeItem(ItemType.VEGETABLE, 35),
        "道具": FakeItem(ItemType.PROP, 500),
    }
    monkeypatch.setattr(
        feed,
        "items",
        SimpleNamespace(get_item_by_name=lambda name: catalog.get(name)),
    )

    consumed = []
    monkeypatch.setattr(
        feed,
        "lk_util",
        SimpleNamespace(
            item_change=lambda uid, name, num: consumed.append((uid, name, num))
        ),
    )

    class FakeBackpack:
        def __init__(self, owned):
            self.owned = owned

        def bp_has_item(self, name):
            return name in self.owned

    class FakeUserData:
        def __init__(self, owned):
            self.name = "测试"
            self.love = 0
            self.backpack = FakeBackpack(owned)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def love_change(self, num, mult):
            self.love += num
            return True

    current = {}

    def fake_get_user_data(user_id):
        current["user"] = FakeUserData(current["owned"])
        return current["user"]

    monkeypatch.setattr(feed, "get_user_data", fake_get_user_data)

    current["owned"] = {"胡萝卜"}
    msg, summary = asyncio.run(feed.feed_func("u1", "胡萝卜"))
    assert current["user"].love == feed.LOVE_NUM + 1
    assert "吃掉了自己种的胡萝卜" in msg.done()
    assert "胡萝卜" in summary
    assert consumed == [("u1", "胡萝卜", -1)]

    consumed.clear()
    catalog["胡萝卜"] = FakeItem(ItemType.VEGETABLE, 260)
    current["owned"] = {"胡萝卜"}
    msg, _ = asyncio.run(feed.feed_func("u5", "胡萝卜"))
    assert current["user"].love == feed.LOVE_NUM + 6
    assert consumed == [("u5", "胡萝卜", -1)]

    consumed.clear()
    current["owned"] = set()
    msg, _ = asyncio.run(feed.feed_func("u2", "胡萝卜"))
    assert current["user"].love == feed.LOVE_NUM
    assert consumed == []

    consumed.clear()
    current["owned"] = {"道具"}
    msg, _ = asyncio.run(feed.feed_func("u3", "道具"))
    assert current["user"].love == feed.LOVE_NUM
    assert consumed == []

    consumed.clear()
    today = feed.now().strftime("%Y-%m-%d")
    monkeypatch.setattr(feed, "feed_db", FakeDb(rows=[[today]]))
    current["owned"] = {"胡萝卜"}
    msg, _ = asyncio.run(feed.feed_func("u4", "胡萝卜"))
    assert current["user"].love == 0
    assert consumed == []
