"""群图库权限：原来的判断恒为假，且 Admin() 没 await。"""

from __future__ import annotations

import asyncio


def _config(**overrides):
    base = {
        "allow_global_store": True,
        "allow_group_store": True,
        "block_group_store": [],
        "global_lib_permission": [],
        "group_lib_permission": {},
    }
    base.update(overrides)
    return base


class _Bot:
    self_id = 10000


def _onebot_group(role: str = "admin", user_id: int = 123456, group_id: int = 654321):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
    from nonebot.adapters.onebot.v11.event import Sender

    return GroupMessageEvent(
        time=0,
        self_id=10000,
        post_type="message",
        sub_type="normal",
        user_id=user_id,
        message_type="group",
        message_id=1,
        message=Message("hi"),
        original_message=Message("hi"),
        raw_message="hi",
        font=0,
        sender=Sender(user_id=user_id, role=role),
        to_me=False,
        group_id=group_id,
    )


def _onebot_private(user_id: int = 123456):
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent
    from nonebot.adapters.onebot.v11.event import Sender

    return PrivateMessageEvent(
        time=0,
        self_id=10000,
        post_type="message",
        sub_type="friend",
        user_id=user_id,
        message_type="private",
        message_id=1,
        message=Message("hi"),
        original_message=Message("hi"),
        raw_message="hi",
        font=0,
        sender=Sender(user_id=user_id),
        to_me=False,
    )


def _qq_group(role: str = "owner"):
    from nonebot.adapters.qq.event import GroupMessageCreateEvent
    from nonebot.adapters.qq.models.qq import GroupMemberAuthor

    return GroupMessageCreateEvent(
        id="m1",
        content="hi",
        timestamp="2026-11-11T00:00:00+08:00",
        author=GroupMemberAuthor(
            id="member-1",
            bot=False,
            member_openid="member-1",
            member_role=role,
        ),
        group_id="g1",
        group_openid="go1",
    )


def _allowed(config, event, monkeypatch) -> bool:
    from ATRI.system.lk_imglib import permission as perm

    monkeypatch.setattr(perm, "plugin_config", config)
    return asyncio.run(perm.GroupImgLibPermission()(_Bot(), event))


def test_group_admin_is_allowed(monkeypatch):
    assert _allowed(_config(), _onebot_group(role="admin"), monkeypatch) is True


def test_group_owner_is_allowed(monkeypatch):
    assert _allowed(_config(), _onebot_group(role="owner"), monkeypatch) is True


def test_plain_member_is_rejected(monkeypatch):
    assert _allowed(_config(), _onebot_group(role="member"), monkeypatch) is False


def test_private_chat_is_rejected(monkeypatch):
    assert _allowed(_config(), _onebot_private(), monkeypatch) is False


def test_qq_group_owner_is_allowed(monkeypatch):
    """QQ 官方适配器也要认（原来两个 isinstance 互斥，永远走不到这里）。"""
    assert _allowed(_config(), _qq_group(role="owner"), monkeypatch) is True


def test_disabled_switch_rejects(monkeypatch):
    config = _config(allow_group_store=False)
    assert _allowed(config, _onebot_group(), monkeypatch) is False


def test_blocked_group_rejects(monkeypatch):
    config = _config(block_group_store=["654321"])
    assert _allowed(config, _onebot_group(), monkeypatch) is False


def test_listed_user_is_allowed(monkeypatch):
    config = _config(group_lib_permission={"654321": ["123456"]})
    assert _allowed(config, _onebot_group(role="member"), monkeypatch) is True
