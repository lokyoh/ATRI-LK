from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.adapters.qq import MessageEvent as QQMessageEvent

ONEBOT = 0
QQ = 1


def mtype(event: Event | None) -> int:
    """0 = OneBot v11，1 = QQ 官方，与 ATRIMessage 的约定一致。"""
    return QQ if isinstance(event, QQMessageEvent) else ONEBOT


def is_group(event: Event | None) -> bool:
    """群聊事件：OneBot 的群消息与 QQ 的群消息（含 @ 群消息）。"""
    return isinstance(event, GroupMessageEvent | GroupMessageCreateEvent)


def user_id(event: Event | None) -> str:
    if event is None:
        return ""
    return str(event.get_user_id())


def group_id(event: Event | None) -> str:
    """群号；私聊与取不到时为空串。两边字段同名。"""
    return str(getattr(event, "group_id", "") or "")


def role(event: Event | None) -> str:
    """群成员身份：owner / admin / member；非群聊或取不到时为空串。"""
    sender = getattr(event, "sender", None)
    if sender is not None:
        return str(getattr(sender, "role", "") or "")
    author = getattr(event, "author", None)
    return str(getattr(author, "member_role", "") or "")
