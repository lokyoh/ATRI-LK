"""配置分节：Section 可选，声明了就导出 sections，没声明就不导出。"""

import pytest

from ATRI.configs import Field, PluginConfig, Section, plugin_config


@pytest.fixture()
def service():
    names = []

    def make(cls, name):
        names.append(name)
        return cls(name, auto_save=False)

    yield make
    for name in names:
        plugin_config.pop(name, None)


def test_no_section_still_exports_flat_fields(service):
    class Flat(PluginConfig):
        a = Field(int, 1, "A")
        b = Field(str, "x", "B")

    schema = service(Flat, "__flat__").describe()

    assert [f["key"] for f in schema["fields"]] == ["a", "b"]
    assert "sections" not in schema


def test_section_claims_fields_declared_after_it(service):
    class Grouped(PluginConfig):
        before = Field(int, 0, "前面")
        basic = Section("basic", "基础")
        a = Field(int, 1, "A")
        b = Field(int, 2, "B")
        advanced = Section("advanced", "进阶", "需要时才改")
        c = Field(int, 3, "C")

    schema = service(Grouped, "__grouped__").describe()

    assert [f["key"] for f in schema["fields"]] == ["before", "a", "b", "c"]
    assert [s["key"] for s in schema["sections"]] == ["basic", "advanced"]
    assert schema["sections"][0]["keys"] == ["a", "b"]
    assert schema["sections"][1]["keys"] == ["c"]
    assert schema["sections"][1]["description"] == "需要时才改"


def test_section_without_label_falls_back_to_key(service):
    class Bare(PluginConfig):
        s = Section("misc")
        a = Field(int, 1, "A")

    schema = service(Bare, "__bare__").describe()

    assert schema["sections"][0]["label"] == "misc"


def test_empty_section_key_is_rejected():
    with pytest.raises(ValueError):
        Section("")


def test_agent_config_sections_cover_every_field(service):
    """分节是给人看的，漏认领的字段会掉进前端「其他」里，必须补上。"""
    from ATRI.system.agent.config import AgentConfig

    schema = service(AgentConfig, "__agent_sections__").describe()

    covered = [key for section in schema["sections"] for key in section["keys"]]
    assert sorted(covered) == sorted(f["key"] for f in schema["fields"])
    assert [s["key"] for s in schema["sections"]][:2] == ["models", "context"]
