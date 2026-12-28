from typing import Literal

from nonebot.adapters.onebot.v11 import Message
from nonebot.adapters.onebot.v11.event import (
    GroupMessageEvent,
    PrivateMessageEvent,
    Sender,
)
from pydantic import BaseModel, Field


def escape_text(s: str, *, escape_comma: bool = True) -> str:
    s = s.replace("&", "&amp;").replace("[", "&#91;").replace("]", "&#93;")
    if escape_comma:
        s = s.replace(",", "&#44;")
    return s


class CommonFields(BaseModel):
    time: int = 1000000
    self_id: int = 1
    post_type: str = "message"
    sub_type: str = "normal"
    message_id: int = 1
    message: Message = Message("test")
    original_message: Message = Message("test")
    raw_message: str = "test"
    font: int = 0
    to_me: bool = False
    sender: Sender = Field(default_factory=Sender)


class GroupMessageEventFields(BaseModel):
    user_id: int = 2000000002
    message_type: Literal["group"] = "group"
    group_id: int = 10000


class PrivateMessageEventFields(BaseModel):
    sub_type: str = "friend"
    user_id: int = 2000000002
    message_type: Literal["private"] = "private"


def fake_event(event_cls, upgrade_cls: type[BaseModel] | None = None, **field):
    values = CommonFields().model_dump()
    if upgrade_cls is not None:
        values.update(upgrade_cls().model_dump())
    if "sender" in field:
        values["sender"] = field["sender"]
    elif not values.get("sender"):
        sender_user = values.get("user_id", values.get("self_id"))
        values["sender"] = Sender(user_id=sender_user)
    if "message" in field:
        message = field["message"]
        if isinstance(message, str):
            message = Message(message)
        values["message"] = message
        if "original_message" not in field:
            values["original_message"] = message
        if "raw_message" not in field:
            values["raw_message"] = str(message)
    values.update(field)
    return event_cls(**values)


def group_message_event(**field) -> GroupMessageEvent:
    if "message" in field:
        field.update({"original_message": field["message"]})
        field.update({"raw_message": str(field["message"])})
    return fake_event(GroupMessageEvent, GroupMessageEventFields, **field)  # type: ignore


def private_message_event(**field) -> PrivateMessageEvent:
    if "message" in field:
        field.update({"original_message": field["message"]})
        field.update({"raw_message": str(field["message"])})
    return fake_event(PrivateMessageEvent, PrivateMessageEventFields, **field)  # type: ignore
