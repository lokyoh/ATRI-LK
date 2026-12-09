"""``QQMessage.cmd`` 生成的标签必须闭合。

真实故障（QQ 官方适配器）：

```
ActionFailed: 400, code=40034109, message=qqbot-cmd-input参数解析失败
```

报错出在 ``/今日运势``，但凶手是它插进正文的绑定提示：未绑定的用户必然
走到 ``QQMessage.cmd("/绑定")``（不带 show 的那个分支），而那一支在
``8465f0a`` 改写时把 ``/>`` 写进了 ``reference`` 的引号里，生成
``reference="false/>`` —— 标签永远不闭合，QQ 侧解析失败。

带 show 的分支是对的，所以问题只在「没有 show」时出现，很容易被漏掉。
注意 ``str.endswith("/>")`` **抓不住这个 bug**：``false/>`` 同样以 ``/>``
结尾，必须整体匹配才算数。
"""

import re

import pytest

from ATRI.message import QQMessage

#: 合法的自闭合写法：属性成对、值里不含引号与尖括号、结尾是 `` />``。
_VALID = re.compile(r'^<qqbot-cmd-input(?: [a-z-]+="[^"<>]*")+ />$')


def test_without_show_is_well_formed():
    """没有 show 的分支曾经把 ``/>`` 吞进引号里。"""
    tag = QQMessage.cmd("/绑定")

    assert _VALID.match(tag), f"标签不合法：{tag!r}"


def test_with_show_is_well_formed():
    tag = QQMessage.cmd("/今日运势", "今日运势")

    assert _VALID.match(tag), f"标签不合法：{tag!r}"


@pytest.mark.parametrize("reference", [True, False])
def test_reference_value_is_clean(reference):
    tag = QQMessage.cmd("/菜单", reference=reference)
    expected = "true" if reference else "false"

    assert f'reference="{expected}"' in tag


def test_text_is_url_encoded():
    """命令里的空格、中文都要转义，否则会被 QQ 当成多个参数。"""
    tag = QQMessage.cmd("/购买 基础商店 改名卡")
    value = tag.split('text="')[1].split('"')[0]

    assert " " not in value
    assert "%" in value


def test_show_present_iff_given():
    """两支的差别只在有没有 show，其余（含闭合方式）必须一致。"""
    plain = QQMessage.cmd("/菜单")
    shown = QQMessage.cmd("/菜单", "菜单")

    assert "show=" not in plain
    assert "show=" in shown
    assert plain.startswith("<qqbot-cmd-input text=")
    assert shown.startswith("<qqbot-cmd-input text=")
    assert _VALID.match(plain) and _VALID.match(shown)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("/lk.绑定1", "1"),
        ("/lk.绑定 名字", "名字"),
        ("普通名称", "普通名称"),
    ],
)
def test_bind_got_strips_repeated_command_prefix(name, expected):
    from ATRI.system.lkbot.handlers.onebot import _strip_repeated_bind_command

    assert _strip_repeated_bind_command(name) == expected


@pytest.mark.parametrize(
    "buggy",
    [
        '<qqbot-cmd-input text="%2F" reference="false/>',
        '<qqbot-cmd-input text="%2F" reference="false"',
        '<qqbot-cmd-input text="%2F" reference=false />',
    ],
)
def test_validator_rejects_broken_tags(buggy):
    """这条校验本身得真能抓到问题，否则测试就是摆设。"""
    assert not _VALID.match(buggy)
