"""功能实现与框架共用的小工具。"""

from ..llm import llm_manager
from ..utils import log
from .function_calling import EnableCheck


def _resolve_account(user_id: str) -> str:
    """解析到主账号；解析失败退回原值，不因为查不到就拒绝。"""
    try:
        from ATRI.system.lkapi.entity.user import user_manager

        return str(user_manager.resolve_user_id(user_id) or user_id)
    except Exception:
        return str(user_id or "")


def _as_bool(value) -> bool:
    """参数可能是 bool，也可能是 "true"/"1"/"是"（模型输出是文本）。"""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes", "是")


def _with_mention(text: str, target: str, mtype: int):
    """把「@某人」拼到正文前面，返回该适配器的 ``Message``。"""
    who = str(target or "").strip()
    if not who:
        return text
    try:
        if mtype == 1:
            from nonebot.adapters.qq import Message as QQMsg
            from nonebot.adapters.qq import MessageSegment as QQSegment

            return QQMsg(QQSegment.mention_user(who)) + QQMsg(QQSegment.text(text))
        from nonebot.adapters.onebot.v11 import Message as OMsg
        from nonebot.adapters.onebot.v11 import MessageSegment as OSegment

        return OMsg(OSegment.at(who)) + OMsg(OSegment.text(text))
    except Exception as exc:
        log.debug(f"构造 @{who} 失败，本条不加 @：{exc}")
        return text


def _embedding_optional() -> EnableCheck:
    """没有向量模型也能用，只是退化成关键词检索。"""
    if not llm_manager.has_slot("embedding"):
        return EnableCheck(reason="未配置向量模型，使用关键词检索")
    return EnableCheck()
