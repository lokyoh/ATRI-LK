"""E 类零散修复：记忆时间感、服务消息清理、搜索 provider、技能读取夹断提示。"""

import time

import pytest

# ------------------------------------------------------------ E3 时间感


def test_render_memories_prefixes_time_hint():
    from ATRI.system.agent.agent.memory.persona import render_memories

    now = time.time()
    rows = [
        {"content": "她怕冷", "created_at": now - 60 * 60 * 30, "emotion": 0.2},
        {"content": "她养了两只猫", "created_at": now - 60 * 60 * 24 * 400},
    ]

    text = render_memories("小明", rows)

    assert "昨天，她怕冷" in text
    assert "去年，她养了两只猫" in text


def test_render_memories_plain_text_has_no_hint():
    from ATRI.system.agent.agent.memory.persona import render_memories

    text = render_memories("小明", ["她怕冷"])

    assert "- 她怕冷" in text
    assert "，" not in text.split("\n")[1]


def test_time_text_buckets():
    from ATRI.system.agent.agent.memory.persona import time_text

    now = time.time()
    assert time_text(now - 60) == "刚刚"
    assert time_text(now - 60 * 60 * 30) == "昨天"
    assert time_text(now - 60 * 60 * 24 * 10) == "前阵子"
    assert time_text(None) == ""


# ------------------------------------------------------------ E2 notice 清理


def test_cleanup_removes_old_notice_files(tmp_path):
    from ATRI.system.agent.agent.daily_task import _cleanup_chat_files

    old = tmp_path / "123"
    old.mkdir()
    stale = old / "2020-01-01.json"
    stale.write_text("{}", encoding="utf-8")

    removed = _cleanup_chat_files(tmp_path)

    assert removed == 1
    assert not stale.exists()


def test_cleanup_keeps_fresh_notice_files(tmp_path):
    from ATRI.system.agent.agent.daily_task import _cleanup_chat_files
    from ATRI.utils.datetime import now

    fresh = tmp_path / "123" / f"{now().strftime('%Y-%m-%d')}.json"
    fresh.parent.mkdir(parents=True)
    fresh.write_text("{}", encoding="utf-8")

    assert _cleanup_chat_files(tmp_path) == 0
    assert fresh.exists()


# ------------------------------------------------------------ E1 搜索 provider


def test_search_disabled_by_unknown_provider(monkeypatch):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.config import config

    register_function_calling()
    previous = {
        "search.enable": config.get("search.enable"),
        "search.provider": config.get("search.provider"),
        "search.api_key": config.get("search.api_key"),
    }
    try:
        config.set("search.enable", True)
        config.set("search.api_key", "k")
        config.set("search.provider", "bing")
        check = FunctionCallingManager.get_can_enable("search")
        assert check.available is False
        assert "bing" in check.reason

        config.set("search.provider", "tavily")
        assert FunctionCallingManager.get_can_enable("search").available is True
    finally:
        for key, value in previous.items():
            config.set(key, value)


# ------------------------------------------------------------ E4 技能夹断


@pytest.fixture()
def skill_with_long_body(tmp_path):
    from ATRI.system.agent.agent.skills.manage import SkillManager

    manager = SkillManager(user_dir=tmp_path / "skills")
    manager.save_user("__long__", "长技能", "正文" * 3000)
    yield manager
    manager.delete_user("__long__")


def test_skill_read_reports_clamp(skill_with_long_body):
    skill = skill_with_long_body.get("__long__")

    text = skill_with_long_body.read(skill, limit=99999)

    assert "已按上限截断" in text


def test_skill_read_no_clamp_note_within_cap(skill_with_long_body):
    skill = skill_with_long_body.get("__long__")

    text = skill_with_long_body.read(skill, limit=100)

    assert "已按上限截断" not in text
    assert "继续读" in text
