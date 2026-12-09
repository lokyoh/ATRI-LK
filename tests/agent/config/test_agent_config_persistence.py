"""开关列表的落盘行为（§6-E / §8-5）。

覆盖两个容易被写错的点：
1. `config.get()` 返回内部引用，原地 append/remove 不会落盘（引用陷阱反例）；
2. 开关必须真的出现在 agent_config.json 里（列表持久化断言）。
"""

import json

import pytest


def _config_file():
    from ATRI.system.agent.config import config

    return config.path


def _read_saved() -> dict:
    path = _config_file()
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def restore_lists():
    from ATRI.system.agent.config import config

    keys = ("function_calling_disable", "skills_disable", "skills_embed")
    previous = {key: list(config.get(key) or []) for key in keys}
    yield
    for key, value in previous.items():
        config.set(key, value)
    assert {key: list(config.get(key) or []) for key in keys} == previous


def test_in_place_mutation_does_not_persist(restore_lists):
    """反例：直接改 config.get() 的返回值，落盘文件不应变化。"""
    from ATRI.system.agent.config import config

    config.set("function_calling_disable", ["__baseline__"])
    path = _config_file()
    before = path.read_text(encoding="utf-8")

    # 陷阱写法：拿到内部引用后原地修改
    inplace = config.get("function_calling_disable")
    inplace.append("__trap__")

    assert config.get("function_calling_disable") == [
        "__baseline__",
        "__trap__",
    ], "get() 返回的确实是内部引用"
    assert path.read_text(encoding="utf-8") == before, "原地修改不应落盘"
    assert "__trap__" not in _read_saved()["function_calling_disable"]

    # 正确写法：构造新列表再 set
    fixed = list(config.get("function_calling_disable"))
    fixed.append("__kept__")
    config.set("function_calling_disable", fixed)

    assert path.read_text(encoding="utf-8") != before
    assert _read_saved()["function_calling_disable"] == [
        "__baseline__",
        "__trap__",
        "__kept__",
    ]


def test_manager_switches_land_in_agent_config_json(restore_lists):
    """SkillManager / FunctionCallingManager 的开关写进 agent_config.json。"""
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingManager,
        register_function_calling,
    )
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    register_function_calling()

    config.set("function_calling_disable", [])
    config.set("skills_disable", [])
    config.set("skills_embed", [])

    FunctionCallingManager.set_manually_enabled("tree", False)
    skill_manager.invalidate()
    skill_manager.set_enabled("farm", False)
    skill_manager.set_embedded("fishing", True)

    saved = _read_saved()
    assert saved["function_calling_disable"] == ["tree"]
    assert saved["skills_disable"] == ["farm"]
    assert saved["skills_embed"] == ["fishing"]

    # 关掉开关同样落盘
    FunctionCallingManager.set_manually_enabled("tree", True)
    skill_manager.set_enabled("farm", True)
    skill_manager.set_embedded("fishing", False)

    saved = _read_saved()
    assert saved["function_calling_disable"] == []
    assert saved["skills_disable"] == []
    assert saved["skills_embed"] == []


def test_delete_pure_user_skill_clears_toggles_from_disk(restore_lists):
    """删除纯用户技能会从磁盘上的两个列表中清掉该名字。"""
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    config.set("skills_disable", [])
    config.set("skills_embed", [])

    skill_manager.save_user("__disposable__", "临时技能", "正文")
    skill_manager.set_enabled("__disposable__", False)
    skill_manager.set_embedded("__disposable__", True)

    saved = _read_saved()
    assert "__disposable__" in saved["skills_disable"]
    assert "__disposable__" in saved["skills_embed"]

    skill_manager.delete_user("__disposable__")

    saved = _read_saved()
    assert "__disposable__" not in saved["skills_disable"]
    assert "__disposable__" not in saved["skills_embed"]


def test_override_delete_keeps_toggles_from_disk(restore_lists):
    """覆盖内置的技能被删除后，同名开关状态保留（开关按名字生效）。"""
    from ATRI.system.agent.agent.skills import skill_manager
    from ATRI.system.agent.config import config

    config.set("skills_disable", [])
    config.set("skills_embed", [])

    skill_manager.invalidate()
    skill_manager.save_user("farm", "覆盖", "覆盖正文")
    skill_manager.set_enabled("farm", False)

    assert _read_saved()["skills_disable"] == ["farm"]

    skill_manager.delete_user("farm")

    saved = _read_saved()
    assert saved["skills_disable"] == ["farm"]
    assert skill_manager.get("farm").enabled is False
    assert skill_manager.get("farm").source.value == "builtin"
