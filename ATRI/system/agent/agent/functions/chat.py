from pathlib import Path
from typing import ClassVar

import anyio

from ATRI.exceptions import str_traceback

from ...utils import log
from ..function_calling import (
    EnableCheck,
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
    FunctionCallingManager,
)
from ..function_permission import FunctionScope
from ..function_shared import _as_bool, _with_mention
from ..sender import ChatSender, is_sent
from ..telemetry import telemetry


class SendMessageFunctionCalling(FunctionCalling):
    function_name = "say"
    aliases = ("send_message",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False
    description = (
        "在聊天里说话。\n"
        "说出你的意图，不用雕琢措辞：intent 写「想表达什么」，"
        "例如「解释钓鱼要先抛钩再收线」，"
        "不要写「你好呀，钓鱼要先抛钩哦」这种最终台词。\n"
        "最终怎么说由聊天模型决定；一句话说完一件事，不要拆成几条重复讲。\n"
        "如果此刻不想说话，就调用 skip(reason=...) 明确跳过，不要用正文代替。"
    )
    essential = True
    args: ClassVar = [
        FunctionCallingArg(
            name="intent",
            _type="str",
            description=(
                "你要表达的意思。像在群里想说什么，不是写文章：\n"
                "  1. 短。一句通常 5-20 字；想说的多就把意思说清楚，别拆成几条\n"
                "  2. 口语。想好语气词与书面语的区别，但不必自己写最终台词\n"
                "  3. 有反应先于有内容。别人说「今天好累」，表达「关心一下」"
                "比「建议注意休息」像人\n"
                "  4. 不写动作描写、不写括号里的心理活动、不列 1234\n"
                "  5. 不要复述对方刚说的话"
            ),
        ),
        FunctionCallingArg(
            name="tone",
            _type="str",
            description="(可选)语气，如「轻松」「敷衍」「认真」；留空按自然语气",
        ),
        FunctionCallingArg(
            name="count",
            _type="int",
            description="(可选)确实要说两件事时才分开说，1-3，默认 1；"
            "同一件事换几种说法不算多件事",
        ),
        FunctionCallingArg(
            name="at",
            _type="bool",
            description="(可选)置为 true 时 @ 正在跟你说话的人；"
            "私聊、或本来就是在直接回答他时不必加。",
        ),
        FunctionCallingArg(
            name="voice",
            _type="bool",
            description="(可选)置为 true 时，这条消息会再附带一条语音。"
            "默认 false。只在短句、情绪明显的时刻用（撒娇、道谢、惊呼、"
            "轻声提醒）；解释、列表、长句、多条回复不要用语音。",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        """降级直发路径。

        正常链路由 `ChatOutbox` 渲染后发送；只有绕过 Outbox 的旧调用
        （测试 / 插件直接调用）才走这里：把 intent 清洗后当最终文本发。
        """
        from ..reply_pipeline import pack_messages, sanitize, split

        intent = str(data.data.get("intent") or "").strip()
        current_history = data.current_history
        if current_history is None:
            raise RuntimeError("发送消息时缺少关联的聊天历史")
        if not intent:
            return None
        # count 只作软上限：先按单条上限切分，再由 pack_messages 压进硬上限，
        # 余下内容并入末条并标记省略，绝不直接丢尾。
        messages = pack_messages(split(sanitize(intent)))
        if not messages:
            return None
        at_first = _as_bool(data.data.get("at"))
        for index, message in enumerate(messages):
            if index == 0 and at_first:
                payload = _with_mention(message, data.mention_target, data.mtype)
            else:
                payload = message
            try:
                result = await data.sender.send(payload)
            except Exception:
                return "发送失败,请勿再次尝试"
            if not is_sent(result):
                return "发送失败,请勿再次尝试"
            current_history.add_response(message)
        return None


class SayExactFunctionCalling(FunctionCalling):
    function_name = "say_exact"
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False
    prompt_hidden = True
    description = (
        "逐字发送内容，唯一跳过聊天模型的发送入口。"
        "只用于代码、命令、配置片段、引用原文或用户明确要求「原样发」。"
        "普通聊天不要用它；想说什么用 say(intent=...)。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(name="text", _type="str", description="要逐字发送的内容"),
        FunctionCallingArg(
            name="at",
            _type="bool",
            description="(可选)置为 true 时 @ 正在跟你说话的人",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        """降级直发路径；正常链路由 Outbox 以 exact job 发送。"""
        from ..reply_pipeline import sanitize

        text = str(data.data.get("text") or "").strip()
        current_history = data.current_history
        if current_history is None:
            raise RuntimeError("发送消息时缺少关联的聊天历史")
        if not text:
            return None
        # 逐字发送唯一允许的清洗只有去代码围栏，不做说话人/动作清洗
        try:
            result = await data.sender.send(text)
        except Exception:
            return "发送失败,请勿再次尝试"
        if not is_sent(result):
            return "发送失败,请勿再次尝试"
        current_history.add_response(sanitize(text) or text)
        return None


class SkipFunctionCalling(FunctionCalling):
    function_name = "skip"
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False
    essential = True
    description = (
        "明确表示本轮不发送任何消息，直接结束思考。\n"
        "适用于：决定不回复、不想主动开口、或者定时提醒此刻不合适说的时候。\n"
        "调用后不会发出任何内容，也不会被追问补发。\n"
        "单独调用即可，不要和 say / md / face 同时使用。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="reason",
            _type="str",
            description="(可选)不发送的原因，只用于记录与排障",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        reason = str(data.data.get("reason") or "").strip()
        sender = data.sender
        if sender is not None:
            sender.skipped = True
            sender.skip_reason = reason
        telemetry.record(
            "skip",
            chat_id=str(data.chat_id or ""),
            reason=reason or None,
        )
        return None


class CallFunctionCalling(FunctionCalling):
    function_name = "call"
    # 任何等级都能调用；真正的权限由被调用的功能自己决定。
    scope = FunctionScope.CHAT
    description = (
        "调用不常用功能。不常用功能不会出现在上面的功能列表里，"
        "它们的具体用法通常写在技能正文中，请按技能给出的功能名与参数调用"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(name="function", _type="str", description="要调用的功能名"),
        FunctionCallingArg(
            name="args",
            _type="dict",
            description='目标功能的参数，写成 {"参数名": 值} 的字典，无参数时省略',
        ),
    ]

    @classmethod
    def can_enable(cls) -> EnableCheck:
        if not FunctionCallingManager.get_rare_available():
            return EnableCheck(available=False, reason="没有可用的不常用功能")
        return EnableCheck()

    @classmethod
    def describe_rare(cls) -> str:
        """当前会话可调用的不常用功能清单。"""
        rare = FunctionCallingManager.get_rare_available()
        if not rare:
            return ""
        from ..function_plugin.manage import function_plugin_manager

        lines: list[str] = []
        for name, func in rare.items():
            owner = function_plugin_manager.owner_of_function(name)
            label = f"（属于功能插件 {owner}）" if owner else ""
            lines.append(f"- {name}{label}: {func.description}")
        return "\n可调用的不常用功能:\n" + "\n".join(lines)

    @staticmethod
    async def call(data: FunctionCallingData):
        from ...brain.action_parser import normalize_args

        requested = str(data.data.get("function") or "").strip()
        if not requested:
            return "请提供要调用的功能名"
        func_name = FunctionCallingManager.resolve_name(requested)
        if func_name == "call":
            return "call 不能调用自己"
        required = data.data.get("args")
        if required is None:
            required = {}
        if not isinstance(required, dict):
            return 'args 必须是 {"参数名": 值} 形式的字典'
        func_cls = FunctionCallingManager.function_calling.get(func_name)
        if func_cls is None:
            known = "、".join(FunctionCallingManager.get_rare_available()) or "无"
            return f"未知的功能:{func_name}，当前可调用的不常用功能:{known}"
        if not FunctionCallingManager.is_rare(func_name):
            return f"功能 {func_name} 不是不常用功能，请直接调用它"
        if not FunctionCallingManager.is_available(
            func_name, data.sender, data.sender_id, data.permission
        ):
            # 第一次求值已经写过拒绝埋点，这里只取原因，不要重复记。
            check = FunctionCallingManager.availability(
                func_name,
                data.sender,
                data.sender_id,
                data.permission,
                record=False,
            )
            return f"功能 {func_name} 当前不可用：{check.reason or '该功能已被关闭'}"
        args, issues = normalize_args(func_cls, required)
        if issues:
            return f"功能 {func_name} 的参数不合规：{'；'.join(issues)}"
        return await FunctionCallingManager.call(
            func_name,
            FunctionCallingData(
                data.sender_id,
                data.chat_id,
                data.sender,
                args,
                data.current_history,
                bot=data.bot,
                permission=data.permission,
            ),
        )


class SendMdMessageFunctionCalling(FunctionCalling):
    function_name = "md"
    aliases = ("send_md_message",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False
    description = (
        "发一张 Markdown 卡片，用于长内容或需要排版的回答。\n"
        "只有文字：可以用标题、列表、表格、代码块，不能带图片。\n"
        "intent 写「这张卡片要讲什么」，不要自己写最终排版；"
        "标题与正文由聊天模型决定。"
    )
    args: ClassVar = [
        FunctionCallingArg(name="intent", _type="str", description="这张卡片要讲什么"),
        FunctionCallingArg(
            name="title",
            _type="str",
            description="(可选)希望使用的标题；留空由聊天模型决定",
        ),
        FunctionCallingArg(
            name="tone", _type="str", description="(可选)语气，如「认真」「轻松」"
        ),
        FunctionCallingArg(
            name="voice",
            _type="bool",
            description="(可选)置为 true 时，卡片发出后再附一条语音复述要点；"
            "默认 false。卡片本身是给人看的，通常不需要朗读。",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        """降级直发路径：不做 Chat 渲染，直接把 intent 当正文发卡片。"""
        from ..function_calling_utils import send_markdown_document
        from ..reply_pipeline import parse_markdown

        intent = str(data.data.get("intent") or "").strip()
        current_history = data.current_history
        if current_history is None:
            raise RuntimeError("发送消息时缺少关联的聊天历史")
        if not intent:
            return None
        title = str(data.data.get("title") or "").strip().strip("#").strip()
        parsed = parse_markdown("", intent)
        if title and not parsed["title"]:
            parsed["title"] = title[:40]
        if not parsed["body"]:
            return None
        try:
            md_file, result = await send_markdown_document(data, parsed)
        except Exception as e:
            log.warning(f"MD发送发生错误:{str_traceback(e)}")
            return "发送失败,请勿再次尝试"
        if not is_sent(result):
            return "发送失败,请勿再次尝试"
        current_history.add_response(f"[md:{md_file}]")
        return None


class ReadMdMessageFunctionCalling(FunctionCalling):
    function_name = "md_read"
    aliases = ("read_md_message",)
    scope = FunctionScope.CHAT
    description = "读回你自己发过的 Markdown 卡片，参数用历史里 [md:文件名] 的文件名"
    args: ClassVar = [
        FunctionCallingArg(
            name="file", _type="str", description="文件名，如 1794506150.27.md"
        )
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        md_file = str(data.data.get("file") or "").strip()
        # 只认纯文件名：允许 ../ 或路径分隔符就能读到配置与密钥。
        if not md_file or md_file != Path(md_file).name:
            return "获取失败"
        try:
            from ...service import plugin

            base = plugin.get_path() / "chat" / str(data.chat_id) / "md"
            md_path = base / md_file
            if not md_path.resolve().is_relative_to(base.resolve()):
                return "获取失败"
            async with await anyio.open_file(md_path, "r", encoding="utf-8") as f:
                content = await f.read()
            return content
        except Exception:
            return "获取失败"


class SendFaceFunctionCalling(FunctionCalling):
    function_name = "face"
    aliases = ("send_face",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = False
    description = (
        "仅在表达自己的强烈情绪时发送表情。\n"
        "intent 写想表达的情绪；具体选哪个表情由聊天模型决定，"
        "不可用时不会发送。"
    )
    args: ClassVar = [
        FunctionCallingArg(
            name="intent", _type="str", description="为什么想发表情、想表达什么情绪"
        ),
        FunctionCallingArg(
            name="with_text",
            _type="bool",
            description="(可选)是否允许聊天模型附一句话，默认 false",
        ),
    ]

    @classmethod
    def is_available_for(cls, sender: ChatSender | None, user_id: str) -> bool:
        if sender is None or type(sender) is ChatSender:
            return False
        # 表情就是一张图：能不能发由通道自己声明。
        can_send = getattr(sender, "can_send_image", None)
        return bool(callable(can_send) and can_send())

    @staticmethod
    async def call(data: FunctionCallingData):
        # 没有 Chat 模型就无法从可用表情中挑选；按 3.5.7 直接不发送。
        # 正常链路由 Outbox 以 face job 交给 ChatModel.render。
        log.debug("face 未经过 Chat 渲染，已跳过（缺少可选表情）")
        return None
