"""分类配置集合与权限覆盖表（计划 3.8.8）。"""

import pytest

from ATRI.configs import ConfigValidationError, Field, PluginConfig
from ATRI.system.agent.config import AgentConfig


@pytest.fixture()
def agent_config():
    cfg = AgentConfig("__permission_test__", auto_save=False)
    try:
        yield cfg
    finally:
        from ATRI.configs import plugin_config

        plugin_config.pop("__permission_test__", None)


def test_schema_exports_category_collection(agent_config):
    schema = agent_config.describe()
    fields = {field["key"]: field for field in schema["fields"]}

    permission = fields["permission"]
    assert permission["type"] == "category-collection"
    assert permission["categoryLabel"] == "label"
    assert permission["fixedKeys"] == ["master", "admin", "user"]
    assert permission["allowAdd"] is False
    assert permission["allowRemove"] is False
    assert permission["itemField"]["type"] == "group"
    assert {child["key"] for child in permission["itemField"]["children"]} == {
        "label",
        "allow",
        "deny",
    }
    assert set(permission["value"]) == {"master", "admin", "user"}

    users = fields["permission_users"]
    assert users["type"] == "category-collection"
    assert users["allowAdd"] is True
    assert users["keyLabel"] == "用户 ID"


def test_defaults_fill_fixed_keys(agent_config):
    assert agent_config.get("permission.master.label") == "主人"
    # 默认没有功能清单：真正的默认权限由每个功能自己的 scope 声明
    assert agent_config.get("permission.admin.allow") == []
    assert agent_config.get("permission.admin.deny") == []
    assert agent_config.get("permission.user.allow") == []
    assert agent_config.get("permission.user.deny") == []


def test_three_write_forms(agent_config):
    agent_config.update({"permission.admin.deny": ["send_message"]})
    assert agent_config.get("permission.admin.deny") == ["send_message"]
    assert agent_config.get("permission.user.deny") == []

    agent_config.update({"permission.admin": {"allow": ["*"], "deny": []}})
    assert agent_config.get("permission.admin.deny") == []
    assert "user" in agent_config.get("permission")

    agent_config.update({"permission": {"master": {"allow": ["*"]}}})
    assert agent_config.last_filled_keys == [
        "permission.admin",
        "permission.user",
    ]
    assert set(agent_config.get("permission")) == {"master", "admin", "user"}
    assert agent_config.get("permission.user.allow") == []


def test_unknown_category_rejected(agent_config):
    with pytest.raises(ValueError, match="不允许新增分类"):
        agent_config.update({"permission.guest": {"allow": []}})


def test_category_cannot_be_cleared(agent_config):
    with pytest.raises(ValueError, match="整体清空"):
        agent_config.update({"permission": None})


def test_dynamic_category_add_and_remove(agent_config):
    agent_config.update({"permission_users.123": {"allow": ["send_message"]}})
    assert agent_config.get("permission_users.123.allow") == ["send_message"]
    assert agent_config.get("permission_users.123.deny") == []

    agent_config.update({"permission_users.123": None})
    assert "123" not in agent_config.get("permission_users")


def test_validation_is_all_or_nothing(agent_config):
    before = agent_config.to_dict()
    with pytest.raises(ConfigValidationError):
        agent_config.update(
            {
                "permission_users.123": {"allow": ["send_message"]},
                "permission.admin.allow": "not-a-list",
            }
        )
    assert agent_config.to_dict() == before


def test_personal_validator(agent_config):
    with pytest.raises(ConfigValidationError, match="downgrade_to"):
        agent_config.update({"permission_users.1": {"downgrade_to": "master"}})


def test_standalone_category_collection_type_check():
    with pytest.raises(ValueError):
        Field(dict, {}, ui_type="category-collection", item_field=Field(str))

    field = Field(
        dict,
        {},
        ui_type="category-collection",
        item_field=Field(dict, {}, children={"name": Field(str, "")}),
        fixed_keys=["a"],
    )
    assert field.allow_add is False
    assert field.allow_remove is False

    with pytest.raises(ValueError):
        Field(
            dict,
            {},
            ui_type="category-collection",
            item_field=Field(dict, {}, children={"name": Field(str, "")}),
            fixed_keys=["a"],
            allow_add=True,
        )


def test_generic_plugin_config_update_still_works():
    class Demo(PluginConfig):
        name = Field(str, "", "名字")
        tags = Field(list, [], "标签", item_type=str)

    cfg = Demo("__generic_demo__", auto_save=False)
    try:
        cfg.update({"name": "atri", "tags": ["a"]})
        assert cfg.get("name") == "atri"
        assert cfg.get("tags") == ["a"]
        with pytest.raises(ConfigValidationError):
            cfg.update({"tags": "not-a-list"})
        assert cfg.get("tags") == ["a"]
    finally:
        from ATRI.configs import plugin_config

        plugin_config.pop("__generic_demo__", None)
