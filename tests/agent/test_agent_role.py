"""角色人设与行为模式提示词测试。"""

from typing import ClassVar

from ATRI.system.agent.agent.role import ATRI, Role


def test_atri_role_prompt_includes_original_traits_and_behavior():
    prompt = ATRI.get_role_prompt()

    assert "亚托莉" in prompt
    assert "萝卜子是对机器人的蔑称" in prompt
    assert "# 你的性格" in prompt
    assert "# 行为模式" in prompt
    # 原著设定：高性能口癖、贪吃、家务笨手笨脚、被叫萝卜子会生气
    assert "我是高性能的嘛！" in prompt
    assert "好吃就是高兴嘛！" in prompt
    assert "笨手笨脚" in prompt
    assert "萝卜子" in prompt
    assert "色鬼" in prompt
    assert prompt.index("# 你的性格") < prompt.index("# 行为模式")


def test_role_prompt_omits_behavior_when_empty():
    class PlainRole(Role):
        role_name = "测试角色"
        nike_name: ClassVar = ["测试"]
        birthday = "1.1"
        appearance = "无"
        personality = "普通"
        description = "用于测试"

    prompt = PlainRole.get_role_prompt()
    assert "测试角色" in prompt
    assert "行为模式" not in prompt
