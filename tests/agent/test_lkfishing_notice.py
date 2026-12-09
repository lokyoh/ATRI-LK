"""钓鱼收杆结果进服务消息，不进聊天历史。"""

import pytest

from ATRI.system.agent.agent import history as mod
from ATRI.system.agent.agent.history import NoticeLogger, recent_service_messages
from ATRI.system.lkfishing.data.fish import FishData


@pytest.fixture()
def notice(tmp_path, monkeypatch):
    logger = NoticeLogger()
    logger.path = tmp_path / "notice"
    monkeypatch.setattr(mod, "notice_logger", logger)
    monkeypatch.setattr(mod, "in_chat_whitelist", lambda _cid: True)
    return logger


@pytest.fixture()
def named(monkeypatch):
    """把用户 ID 换成可读名字，断言不必依赖真实用户库。"""
    import ATRI.system.lkfishing as fish_mod

    monkeypatch.setattr(fish_mod.lk_util, "get_name", lambda _uid: "小明")


def _catch(name, quality=None, length=None, top=100):
    class _Inner:
        pass

    inner = _Inner()
    inner.name = name
    inner.size = {"min": 10, "max": top}
    data = FishData.__new__(FishData)
    data.fish = inner
    data.quality = quality
    data.length = length
    return data


def test_take_summary_lists_fish_with_quality(named):
    from ATRI.system.lkfishing import take_summary

    out = take_summary("10001", {_catch("鲫鱼", "金"): 1})
    assert "小明钓到了" in out
    assert "鲫鱼-金×1" in out


def test_take_summary_handles_treasure_items(named):
    from ATRI.system.lkfishing import take_summary

    assert "宝箱×2" in take_summary("10001", {"宝箱": 2})


def test_take_summary_multiple_catches(named):
    from ATRI.system.lkfishing import take_summary

    out = take_summary("10001", {_catch("鲫鱼", "银"): 1, _catch("鲤鱼"): 3})
    assert "鲫鱼-银×1" in out
    assert "鲤鱼×3" in out


def test_take_summary_falls_back_to_user_id(monkeypatch):
    import ATRI.system.lkfishing as fish_mod

    monkeypatch.setattr(fish_mod.lk_util, "get_name", lambda _uid: None)
    out = fish_mod.take_summary("99999", {_catch("鲫鱼"): 1})
    assert "99999" in out


def test_take_summary_omits_description(named):
    """介绍不进提示词。"""
    from ATRI.system.lkfishing import take_summary

    out = take_summary("10001", {_catch("鲫鱼", "金", 42): 1})
    assert "介绍" not in out


def test_take_summary_includes_length_and_max(named):
    from ATRI.system.lkfishing import take_summary

    out = take_summary("10001", {_catch("鲫鱼", "金", 42, top=100): 1})
    assert "42cm" in out
    assert "最大100cm" in out


def test_take_summary_marks_record_length(named):
    from ATRI.system.lkfishing import take_summary

    out = take_summary("10001", {_catch("鲫鱼", "铱", 100, top=100): 1})
    assert "最大长度!" in out


def test_take_summary_no_length_when_absent(named):
    """宝藏没有 length，不能拼出 None。"""
    from ATRI.system.lkfishing import take_summary

    out = take_summary("10001", {"宝箱": 1})
    assert "cm" not in out
    assert "None" not in out


def test_fishing_notice_lands_in_notice_store(named, notice):
    from ATRI.system.lkfishing import take_summary

    summary = take_summary("10001", {_catch("鲫鱼", "金"): 1})
    assert mod.log_service_message("100000002", summary, service="钓鱼")
    rows = recent_service_messages("100000002")
    assert len(rows) == 1
    assert "[钓鱼]" in rows[0]
    assert "鲫鱼-金" in rows[0]
