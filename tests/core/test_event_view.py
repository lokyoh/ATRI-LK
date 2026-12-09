"""事件字段的统一读取：两个适配器的差异只在这里。"""

from __future__ import annotations

from ATRI.adapter.view import ONEBOT, QQ, group_id, is_group, mtype, role, user_id


def _onebot_group(role_name: str = "admin"):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
    from nonebot.adapters.onebot.v11.event import Sender

    return GroupMessageEvent(
        time=0,
        self_id=10000,
        post_type="message",
        sub_type="normal",
        user_id=123456,
        message_type="group",
        message_id=1,
        message=Message("hello"),
        original_message=Message("hello"),
        raw_message="hello",
        font=0,
        sender=Sender(user_id=123456, role=role_name),
        to_me=False,
        group_id=654321,
    )


def _onebot_private():
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent
    from nonebot.adapters.onebot.v11.event import Sender

    return PrivateMessageEvent(
        time=0,
        self_id=10000,
        post_type="message",
        sub_type="friend",
        user_id=123456,
        message_type="private",
        message_id=1,
        message=Message("hello"),
        original_message=Message("hello"),
        raw_message="hello",
        font=0,
        sender=Sender(user_id=123456),
        to_me=False,
    )


def _qq_group(cls_name: str = "GroupMessageCreateEvent", member_role: str = "owner"):
    import nonebot.adapters.qq.event as qq_event
    from nonebot.adapters.qq.models.qq import GroupMemberAuthor

    cls = getattr(qq_event, cls_name)
    return cls(
        id="msg-1",
        content="hello",
        timestamp="2026-11-11T00:00:00+08:00",
        author=GroupMemberAuthor(
            id="member-1",
            bot=False,
            member_openid="member-1",
            member_role=member_role,
        ),
        group_id="group-1",
        group_openid="group-openid-1",
    )


class TestOneBot:
    def test_group_fields(self):
        event = _onebot_group()

        assert is_group(event) is True
        assert group_id(event) == "654321"
        assert user_id(event) == "123456"
        assert role(event) == "admin"
        assert mtype(event) == ONEBOT

    def test_private_fields(self):
        event = _onebot_private()

        assert is_group(event) is False
        assert group_id(event) == ""
        assert role(event) == ""
        assert mtype(event) == ONEBOT


class TestQQ:
    def test_group_fields(self):
        event = _qq_group()

        assert is_group(event) is True
        assert group_id(event) == "group-1"
        assert user_id(event) == "member-1"
        assert role(event) == "owner"
        assert mtype(event) == QQ

    def test_at_message_is_a_group_event(self):
        """GroupAtMessageCreateEvent 是 GroupMessageCreateEvent 的子类。"""
        event = _qq_group("GroupAtMessageCreateEvent")

        assert is_group(event) is True
        assert mtype(event) == QQ


class TestMissing:
    def test_none_is_empty(self):
        assert user_id(None) == ""
        assert group_id(None) == ""
        assert role(None) == ""
        assert is_group(None) is False
        assert mtype(None) == ONEBOT
