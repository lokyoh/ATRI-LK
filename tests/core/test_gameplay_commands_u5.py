"""U5：玩法高频命令别名与 /菜单 按玩法分组展示。"""

from __future__ import annotations


def test_high_frequency_gameplay_command_aliases_registered():
    from ATRI.service import ServiceTools

    fishing = ServiceTools("钓鱼").load_service().cmd_list
    assert "钓鱼.信息" in fishing["钓鱼.我的信息"]["aliases"]
    assert "抛钩" in fishing["钓鱼"]["aliases"]
    assert "收杆" in fishing["收线"]["aliases"]
    assert "钓鱼.去" in fishing["钓鱼.前往"]["aliases"]
    assert "钓鱼.换上" in fishing["钓鱼.装备"]["aliases"]

    farm = ServiceTools("农场").load_service().cmd_list
    assert "种植" in farm["播种"]["aliases"]
    assert "松土" in farm["锄地"]["aliases"]
    assert "灌溉" in farm["浇水"]["aliases"]
    assert "收割" in farm["收获"]["aliases"]
    assert "追肥" in farm["施肥"]["aliases"]
    assert "农场.清除" in farm["农场.铲除"]["aliases"]
    assert "农场.天气预报" in farm["农场.天气预报订阅"]["aliases"]


def test_menu_groups_gameplay_services():
    from ATRI.system.help.data_source import Helper

    Helper.get_typed_services(force=True)
    text = Helper.menu()
    assert "【玩法】" in text
    assert "【其他】" in text
    for service in ("钓鱼", "农场", "宠物"):
        assert service in text
    assert "/帮助 钓鱼" in text

    qq = Helper.qq_menu()
    assert "## 玩法" in qq
    assert "## 其他" in qq
    assert "宠物" in qq


def test_menu_does_not_advertise_bare_group_prefix_as_command():
    from ATRI.system.help.data_source import Helper

    groups = dict(Helper._gameplay_menu_groups())
    # 宠物全部指令都带「宠物.」前缀，本身没有顶层 /宠物 命令
    assert groups["宠物"] == []
    assert "我的农场" in groups["农场"]
    assert "钓鱼" in groups["钓鱼"]
