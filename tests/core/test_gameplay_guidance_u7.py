"""U7：lkfishing / lkfarm / lkpet 操作失败文案的下一步指引。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def test_lkpet_action_point_shortage_mentions_reset():
    from ATRI.system.lkpet.core import interaction

    pet = SimpleNamespace(action_points=0)
    daily_config = {"action_points": {"costs": {"feed": 2}}}

    with pytest.raises(ValueError) as exc:
        interaction.check_action_point(pet, "feed", daily_config=daily_config)

    assert "明天 00:00 重置" in str(exc.value)


def test_fishing_missing_gear_points_to_shop():
    from ATRI.system.lkfishing.data.exception import NoBait, NoFishingRod

    for exc in (NoFishingRod(), NoBait()):
        assert "/钓鱼.装备" in exc.message
        assert "/商店列表" in exc.message


def test_fishing_guidance_messages(monkeypatch):
    from ATRI.system.lkfishing import data_source as ds

    with pytest.raises(ValueError, match="/钓鱼.前往"):
        ds.FishingController.get_fish_weight("unknown", 0)

    fc = ds.FishingController
    monkeypatch.setattr(fc, "player_fishing_data", {})
    monkeypatch.setattr(
        ds, "get_fish_user_data", lambda user_id: SimpleNamespace(position="unknown")
    )
    with pytest.raises(ds.FishingException, match="/钓鱼.前往"):
        fc.add_new_fishing_man("u1")

    with pytest.raises(ds.FishingException, match="/钓鱼 抛钩"):
        fc.take_up("u1")


def test_fishing_stamina_shortage_mentions_reset(monkeypatch):
    from ATRI.system.lkfishing import data_source as ds

    fc = ds.FishingController
    monkeypatch.setattr(fc, "player_fishing_data", {})
    monkeypatch.setattr(fc, "fish_area_data", {"lake": []})

    info = SimpleNamespace(
        position="lake",
        get_bait=lambda: SimpleNamespace(time=0),
        get_fishing_rod=lambda: SimpleNamespace(time=0),
        get_fishing_tackle=lambda: None,
    )
    monkeypatch.setattr(ds, "get_fish_user_data", lambda user_id: info)

    class _FarmCM:
        def __enter__(self):
            return SimpleNamespace(endurance_change=lambda n: False)

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(ds, "get_user_farm_data", lambda user_id: _FarmCM())

    with pytest.raises(ds.FishingException, match="00:00 重置"):
        fc.add_new_fishing_man("u1")


def _farm_user(fields):
    from ATRI.system.lkfarm.system.farm_user import UserFarmData

    user = object.__new__(UserFarmData)
    user.id = "u1"
    user.endurance = 0
    user.exp = 0
    user.lucky = 0
    user.fields = fields
    return user


def _field(**kwargs):
    defaults = {
        "state": 1,
        "crop": "",
        "water": 0,
        "crop_can_harvest": lambda: False,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_farm_failure_messages_have_next_steps(monkeypatch):
    from ATRI.system.lkfarm.system import farm_user as fu

    class _Crop:
        def __init__(self, growable: bool):
            self._growable = growable

        def growable(self, month):
            return self._growable

    monkeypatch.setattr(fu, "crop_data_list", {"测试作物": _Crop(False)})
    user = _farm_user([_field(state=0)])
    ok, msg = user.seeding("A", 1, "测试作物", SimpleNamespace())
    assert ok is False and "/锄地" in msg

    user = _farm_user([_field(state=1, crop="")])
    ok, msg = user.seeding("A", 1, "不存在的作物", SimpleNamespace())
    assert ok is False and "作物数据未找到" in msg and "/播种" in msg

    ok, msg = user.seeding("A", 1, "测试作物", SimpleNamespace())
    assert ok is False and "种子商店随季节更新" in msg and "/商品列表" in msg

    monkeypatch.setattr(fu, "crop_data_list", {"测试作物": _Crop(True)})
    user = _farm_user([_field(state=1, crop="")])
    fake_user_data = SimpleNamespace(item_num_change=lambda name, num: False)
    ok, msg = user.seeding("A", 1, "测试作物", fake_user_data)
    assert ok is False and "背包中没有" in msg and "/商品列表" in msg

    ok, msg = _farm_user([_field(state=1, water=1)]).watering("A", 1)
    assert ok is False and "/我的农场" in msg

    ok, msg = _farm_user([_field(state=1, water=0)]).watering("A", 1)
    assert ok is False and "00:00 重置" in msg

    ok, msg = _farm_user([_field(state=1, crop="")]).harvesting(
        "A", 1, SimpleNamespace()
    )
    assert ok is False and "/播种" in msg

    ok, msg = _farm_user([_field(state=1, crop="未知")]).harvesting(
        "A", 1, SimpleNamespace()
    )
    assert ok is False and "/农场.铲除" in msg

    ok, msg = _farm_user([_field(state=1, crop="测试作物")]).harvesting(
        "A", 1, SimpleNamespace()
    )
    assert ok is False and "/我的农场" in msg

    ok, msg = _farm_user([_field(state=1)]).hoeing("A", 1)
    assert ok is False and "/播种" in msg

    ok, msg = _farm_user([_field(state=1, crop="测试作物")]).fertilization(
        "A", 1, "基础肥料", SimpleNamespace()
    )
    assert ok is False and "/施肥" in msg

    monkeypatch.setattr(fu, "fertilizer_data_list", {"基础肥料": object()})
    ok, msg = _farm_user([_field(state=1, crop="")]).fertilization(
        "A",
        1,
        "基础肥料",
        SimpleNamespace(item_num_change=lambda name, num: False),
    )
    assert ok is False and "背包中没有" in msg and "/商品列表" in msg

    ok, msg = _farm_user([_field(state=1, crop=None)]).c_remove("A", 1)
    assert ok is False and "/播种" in msg

    ok, msg = _farm_user([_field(state=1, crop="测试作物")]).c_remove("A", 1)
    assert ok is False and "00:00 重置" in msg


def test_farm_unknown_item_messages(monkeypatch):
    from ATRI.system.lkfarm import data_source as ds

    msg = ds.FarmSystem.seeding(None, "A1", "不存在的种子", None)
    assert "没有物品" in msg and "/播种" in msg

    msg = ds.FarmSystem.fertilization(None, "A1", "不存在的肥料", None)
    assert "没有物品" in msg and "/施肥" in msg
