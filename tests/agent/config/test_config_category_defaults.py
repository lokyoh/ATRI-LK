"""分类集合新增分类时，子字段要带默认值。"""

from ATRI.configs.plugin_config import Field, PluginConfig


def _schema(field: Field) -> dict:
    class Demo(PluginConfig):
        pass

    Demo._fields = {"target": field}
    instance = Demo("__schema_probe__", auto_save=False)
    try:
        return instance.describe()
    finally:
        from ATRI.configs import plugin_config as store

        store.pop("__schema_probe__", None)


def test_nested_category_children_carry_defaults():
    """前端新增分类直接读 child.value；空字典会让卡片一片空白。"""
    field = Field(
        dict,
        {},
        ui_type="category-collection",
        key_label="机器人 ID",
        allow_add=True,
        item_field=Field(
            dict,
            {},
            children={
                "label": Field(str, ""),
                "chats": Field(
                    dict,
                    {},
                    ui_type="category-collection",
                    key_label="群号",
                    allow_add=True,
                    item_field=Field(
                        dict,
                        {},
                        children={
                            "enabled": Field(bool, True),
                            "interval": Field(int, 120),
                            "morning_plan": Field(bool, False),
                            "morning_hour": Field(int, 6),
                        },
                    ),
                ),
            },
        ),
    )

    schema = _schema(field)
    target = next(f for f in schema["fields"] if f["key"] == "target")
    robot_children = target["itemField"]["children"]
    assert {c["key"]: c["value"] for c in robot_children} == {
        "label": "",
        "chats": {},
    }

    chats = next(c for c in robot_children if c["key"] == "chats")
    group_children = chats["itemField"]["children"]
    assert {c["key"]: c["value"] for c in group_children} == {
        "enabled": True,
        "interval": 120,
        "morning_plan": False,
        "morning_hour": 6,
    }


def test_item_field_default_overrides_child_default():
    field = Field(
        dict,
        {},
        ui_type="category-collection",
        allow_add=True,
        item_field=Field(
            dict,
            {"interval": 30},
            children={
                "interval": Field(int, 120),
                "enabled": Field(bool, True),
            },
        ),
    )

    schema = _schema(field)
    target = next(f for f in schema["fields"] if f["key"] == "target")
    values = {c["key"]: c["value"] for c in target["itemField"]["children"]}
    assert values["interval"] == 30
    assert values["enabled"] is True
