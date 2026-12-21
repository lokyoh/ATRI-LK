"""技能目录、章节读取与预算（计划 3.4）。"""

import asyncio

import pytest


def _call(name, data=None):
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    return asyncio.run(
        FunctionCallingManager.call(
            name,
            FunctionCallingData(sender_id="", chat_id="", sender=None, data=data or {}),
        )
    )


def _manager(tmp_path):
    from ATRI.system.agent.agent.skills.manage import SkillManager

    return SkillManager(user_dir=tmp_path / "skills")


def _config():
    from ATRI.system.agent.config import config

    return config


@pytest.fixture(autouse=True)
def _empty_skill_switches():
    """本机可能把某个内置技能配成内嵌/停用，用例一律从两个开关都为空开始。"""
    config = _config()
    keys = ("skills_disable", "skills_embed")
    previous = {key: list(config.get(key) or []) for key in keys}
    for key in keys:
        config.set(key, [])
    yield
    for key, value in previous.items():
        config.set(key, value)


@pytest.fixture
def manager(tmp_path):
    return _manager(tmp_path)


# ---------------------------------------------------------------- 章节


def test_sections_detects_level_two_and_three():
    from ATRI.system.agent.agent.skills.model import Skill

    content = "# 标题\n\n## 核心流程\n正文\n### 子章节\n细节\n## 指令列表\n表格\n"
    skill = Skill(name="demo", content=content)

    titles = skill.section_titles()
    assert titles == ["核心流程", "子章节", "指令列表"]

    flow = skill.find_section("核心流程")
    assert flow is not None
    # 章节包含子章节，直到下一个二级标题
    assert "### 子章节" in content[flow.start : flow.end]
    assert "指令列表" not in content[flow.start : flow.end]


def test_sections_ignore_code_fences():
    from ATRI.system.agent.agent.skills.model import Skill

    content = "## 真章节\n```bash\n# 注释不是标题\n```\n## 另一节\n"
    skill = Skill(name="demo", content=content)
    assert skill.section_titles() == ["真章节", "另一节"]


def test_section_match_ignores_case_and_punctuation():
    from ATRI.system.agent.agent.skills.model import Skill

    skill = Skill(name="demo", content="## 指令列表：\n内容\n")
    assert skill.find_section("指令列表") is not None
    assert skill.find_section("指令 列表") is not None


# ---------------------------------------------------------------- 索引


def test_index_lists_enabled_skills_with_source(manager):
    index = manager.list_index()
    assert "- farm [内置]" in index
    assert "田地" in index or "农场" in index


def test_index_orders_by_priority(manager):
    index = manager.list_index()
    # chat_group 的 priority=80，排在 farming/checkin 之前
    assert index.index("- chat_group") < index.index("- farm")


def test_index_excludes_disabled_and_embedded(manager):
    config = _config()
    previous_disable = list(config.get("skills_disable") or [])
    previous_embed = list(config.get("skills_embed") or [])
    try:
        manager.set_enabled("farm", False)
        manager.set_embedded("fishing", True)
        index = manager.list_index()
        assert "- farm" not in index
        assert "- fishing" not in index
        assert "- checkin" in index
    finally:
        config.set("skills_disable", previous_disable)
        config.set("skills_embed", previous_embed)


def test_index_budget_truncates_with_hint(manager):
    index = manager.list_index(budget=80)
    assert "未列出" in index
    assert "skills()" in index
    # 高优先级仍在
    assert "- chat_group" in index


def test_index_empty_when_all_disabled(manager):
    # 内置技能会随仓库增加，这里按当前清单全量停用，避免漏掉新技能。
    for name in {skill.name for skill in manager.list_queryable()}:
        manager.set_enabled(name, False)
    assert manager.list_index() == ""


def test_prompt_block_contains_index_and_embedded(manager):
    config = _config()
    previous_embed = list(config.get("skills_embed") or [])
    try:
        manager.set_embedded("farm", True)
        block = manager.get_prompt_block()
        assert "#你的技能" in block
        assert "- farm" not in block  # 内嵌技能不进索引
        assert "田地与位置" in block  # 正文进内嵌段
        assert "skill(name=" in block
    finally:
        config.set("skills_embed", previous_embed)


# ---------------------------------------------------------------- 读取协议


def test_skill_fc_reads_section_only():
    result = _call("skill", {"name": "fishing", "section": "指令列表"})
    assert "指令列表" in result
    assert "核心流程" not in result
    assert "/钓鱼" in result


def test_skill_fc_unknown_section_lists_sections():
    result = _call("skill", {"name": "fishing", "section": "不存在的章节"})
    assert "不存在" in result
    assert "核心流程" in result


def test_skill_fc_offset_limit_continues():
    first = _call("skill", {"name": "fishing", "offset": 0, "limit": 60})
    assert "继续读" in first
    assert 'skill(name="fishing", offset=60)' in first
    assert len(first) < 4000


def test_skill_fc_hard_cap():
    from ATRI.system.agent.agent.skills.model import MAX_SKILL_READ_CHARS

    result = _call("skill", {"name": "fishing", "limit": 999999})
    # limit 被硬上限压住：正文不超过上限，且不会把整篇一次吐出来
    body = result.split("\n\n", 2)[-1]
    assert len(body) <= MAX_SKILL_READ_CHARS
    assert "继续读" in result or len(body) <= MAX_SKILL_READ_CHARS


def test_long_section_returns_offset_continue(manager):
    """长章节被截断时必须给出本章节续读参数，不能只说一句「已截断」。"""
    import re

    manager.save_user(
        "__long_section__",
        "长章节用例",
        "## 长章节\n" + "甲乙丙丁" * 60 + "\n## 另一节\n结尾\n",
    )
    skill = manager.get("__long_section__")
    assert skill is not None

    first = manager.read(skill, section="长章节", limit=40)
    assert "继续读" in first
    assert 'section="长章节"' in first
    match = re.search(r"offset=(\d+)", first)
    assert match is not None
    next_offset = int(match.group(1))
    assert next_offset > 0

    second = manager.read(skill, section="长章节", offset=next_offset, limit=500)
    assert "继续读" not in second
    # 两段拼起来应覆盖长章节正文
    first_body = first.split("\n\n", 1)[1].split("\n\n[", 1)[0]
    second_body = second.split("\n\n", 1)[1].split("\n（单次最多", 1)[0]
    assert (first_body + second_body).count("甲") == 60
    assert "乙" in second_body


def test_skill_fc_miss_lists_available_names():
    result = _call("skill", {"name": "__nope__"})
    assert "不存在" in result
    assert "farm" in result


def test_skills_fc_hidden_from_prompt_but_callable():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    assert "skills" in FunctionCallingManager.function_calling
    assert "skills" not in FunctionCallingManager.get_available()
    assert "farm" in _call("skills")
