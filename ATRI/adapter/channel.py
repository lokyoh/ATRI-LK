from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Any

#: 默认重试次数（不含首次）。只有「明确未发送」才重试，未知不重试，
#: 避免平台其实已经收到、重试又发一遍。
DEFAULT_RETRIES = 2

#: 重试间隔（秒）。平台拒绝通常是瞬时的，短间隔就够；太长会让整轮对话卡住。
RETRY_DELAY = 0.5


class SendOutcome(str, Enum):
    """一次发送的结果。"""

    SENT = "sent"
    """平台确认已发送。"""
    NOT_SENT = "not_sent"
    """确认没发出去（平台拒绝、能力不支持、内容为空）。"""
    UNKNOWN = "unknown"
    """调用中途异常/超时，无法确认对方是否收到。"""
    SKIPPED = "skipped"
    """模型明确决定本轮不发送（不是投递失败，不应重试）。"""


@dataclass(frozen=True)
class SendResult:
    """发送结果。真假值等同于「是否确认送达」。"""

    outcome: SendOutcome
    error: str = ""
    detail: str = ""

    @property
    def sent(self) -> bool:
        return self.outcome is SendOutcome.SENT

    @property
    def unknown(self) -> bool:
        return self.outcome is SendOutcome.UNKNOWN

    def __bool__(self) -> bool:
        return self.sent


SENT = SendResult(SendOutcome.SENT)
NOT_SENT = SendResult(SendOutcome.NOT_SENT)
UNKNOWN = SendResult(SendOutcome.UNKNOWN)


def sent(detail: str = "") -> SendResult:
    return SendResult(SendOutcome.SENT, detail=detail)


def not_sent(error: str = "", detail: str = "") -> SendResult:
    return SendResult(SendOutcome.NOT_SENT, error=error, detail=detail)


def unknown(error: str = "", detail: str = "") -> SendResult:
    return SendResult(SendOutcome.UNKNOWN, error=error, detail=detail)


def is_timeout_error(exc: BaseException) -> bool:
    """这个异常是不是「等结果等到超时」。

    真实适配器不会直接抛内建 ``TimeoutError``：OneBot v11 超时会包成
    ``NetworkError("WebSocket call api ... timeout")``，QQ 官方经 httpx
    抛出的也是 ``ReadTimeout`` / ``ConnectTimeout`` 这类子类。只看
    ``isinstance(exc, TimeoutError)`` 会把「可能已经送达」误判成「确认没发」，
    接着重试就是两条。这里同时看异常链、类名与消息里的 timeout 字样。
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, TimeoutError | asyncio.TimeoutError):
            return True
        name = type(current).__name__.casefold()
        if "timeout" in name:
            return True
        text = str(current).casefold()
        if "timeout" in text or "timed out" in text:
            return True
        current = current.__cause__ or current.__context__
    return False


def classify_error(exc: BaseException) -> SendOutcome:
    """异常分类。

    超时是唯一「可能已经送达」的常见情况；其余异常按未发送处理，
    重试是安全的（平台在拒绝时不会同时又发出去）。
    """
    if is_timeout_error(exc):
        return SendOutcome.UNKNOWN
    return SendOutcome.NOT_SENT


def is_sent(result: Any) -> bool:
    """兼容旧发送方的判定：``None`` 视为成功，``False`` 视为失败。"""
    if result is None or result is True:
        return True
    if result is False:
        return False
    if isinstance(result, SendResult):
        return result.sent
    return bool(result)


def outcome_of(result: Any) -> SendOutcome:
    """把旧式 ``bool | None`` 发送结果归一成 :class:`SendOutcome`。"""
    if result is None or result is True:
        return SendOutcome.SENT
    if result is False:
        return SendOutcome.NOT_SENT
    if isinstance(result, SendResult):
        return result.outcome
    return SendOutcome.SENT if result else SendOutcome.NOT_SENT


class Channel:
    """发送通道基类。

    子类只需实现 ``_send_once``（失败就抛），重试、能力判断与结果归一
    都在这里完成。
    """

    #: 0 = OneBot（md 渲染成图片），1 = QQ（发 Markdown 卡片）
    mtype = 0

    async def _send_once(self, message) -> None:
        raise NotImplementedError

    def can_send_image(self) -> bool:
        return False

    def can_send_record(self) -> bool:
        return False

    def image_message(self, image):
        from ATRI.message import img_msg

        return img_msg(image)

    def record_message(self, path):
        from ATRI.message import rec_msg_from_path

        return rec_msg_from_path(path)

    async def send(self, message, *, retries: int = DEFAULT_RETRIES) -> SendResult:
        """发送一条原始消息（文本或消息段）。

        只有 ``NOT_SENT`` 会重试；``UNKNOWN`` 直接返回，调用方可以据此
        避免重复发送。
        """
        last = NOT_SENT
        for attempt in range(max(0, int(retries)) + 1):
            try:
                await self._send_once(message)
                return SENT
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last = SendResult(classify_error(exc), error=str(exc))
                if last.unknown or attempt >= retries:
                    return last
                if RETRY_DELAY > 0:
                    await asyncio.sleep(RETRY_DELAY)
        return last

    async def _prepare_outbound(self, messages: list[str]) -> list[str]:
        from ATRI import hooks as atri_hooks
        from ATRI import trace as atri_trace

        recorder = atri_trace.current()
        ctx = atri_hooks.OutgoingContext(
            messages=list(messages),
            target=str(getattr(self, "chat_id", "") or ""),
            source="channel",
            trace_id=recorder.trace_id if recorder is not None else "",
            recorder=recorder,
        )
        return await atri_hooks.dispatch_before_send(ctx)

    async def send_text(self, text, *, apply_hooks: bool = True) -> SendResult:
        body = str(text or "").strip()
        if not body:
            return not_sent("内容为空")
        chunks = [body]
        if apply_hooks:
            chunks = await self._prepare_outbound(chunks)
            if not chunks:
                return not_sent("内容被钩子取消")
        result = SENT
        for chunk in chunks:
            result = await self.send(chunk)
            if result.outcome is not SendOutcome.SENT:
                return result
        return result

    async def send_markdown(
        self, document: str, *, apply_hooks: bool = True
    ) -> SendResult:
        """发送 Markdown；QQ 官方卡片失败时回落纯文本。"""
        body = str(document or "").strip()
        if not body:
            return not_sent("内容为空")
        if apply_hooks:
            chunks = await self._prepare_outbound([body])
            if not chunks:
                return not_sent("内容被钩子取消")
            body = "\n\n".join(chunks)

        if self.mtype == 1:
            from ATRI.message import QQMessage

            # 卡片失败就直接回落文本：重试三次再回落只会让对话卡住。
            result = await self.send(QQMessage.md_msg(body), retries=0)
            if result.outcome is not SendOutcome.NOT_SENT:
                # 已送达或状态未知（超时）都不能再发一遍纯文本：
                # 后者平台可能已经收到，回落就是第二条。
                return result
            fallback = await self.send_text(body, apply_hooks=False)
            if fallback.sent:
                return sent("markdown_fallback")
            return fallback

        try:
            from ATRI.message import img_msg
            from ATRI.system.htmlrender import md_to_pic

            image = await md_to_pic(body)
        except Exception as exc:
            fallback = await self.send_text(body, apply_hooks=False)
            if fallback.sent:
                return sent("markdown_fallback")
            return SendResult(fallback.outcome, error=str(exc), detail="render_failed")

        result = await self.send(img_msg(image))
        if result.outcome is not SendOutcome.NOT_SENT:
            # 同 QQ 卡片：超时属于未知，不能再补一条纯文本。
            return result
        fallback = await self.send_text(body, apply_hooks=False)
        if fallback.sent:
            return sent("markdown_fallback")
        return fallback

    async def send_image(self, image) -> SendResult:
        if not self.can_send_image():
            return not_sent("通道不支持图片")
        return await self.send(self.image_message(image))

    async def send_record(self, path) -> SendResult:
        if not self.can_send_record():
            return not_sent("通道不支持语音")
        return await self.send(self.record_message(path))

    async def finish(self, message=None) -> SendResult:
        if message is None:
            return SENT
        return await self.send(message)


class MatcherChannel(Channel):
    """由 matcher 负责发送的通道：事件响应里最常用。"""

    def __init__(self, matcher) -> None:
        self.matcher = matcher

    async def _send_once(self, message) -> None:
        await self.matcher.send(message)

    def can_send_image(self) -> bool:
        return True

    def can_send_record(self) -> bool:
        return True


class BotChannel(Channel):
    """直接拿 bot 往会话里发消息，不经过 matcher。

    主动开口、定时任务没有 matcher，只能走 bot 原生 API。平台差异交给
    Agent 的 ``send_to_chat``（它同时负责「群是否还在」的核实），这里只
    管重试与结果归一。
    """

    def __init__(self, bot, chat_id: str) -> None:
        from ATRI.system.agent.agent.sender import bot_mtype

        self.bot = bot
        self.chat_id = str(chat_id)
        self.mtype = bot_mtype(bot)

    async def _send_once(self, message) -> None:
        from ATRI.system.agent.agent.sender import send_to_chat

        if not await send_to_chat(
            self.bot, self.chat_id, message, raise_on_timeout=True
        ):
            raise ChannelSendError(f"发送到会话 {self.chat_id} 失败")

    def can_send_image(self) -> bool:
        return True

    def can_send_record(self) -> bool:
        return self.mtype == 1

    def image_message(self, image):
        if self.mtype == 1:
            from ATRI.message import QQMessage

            return QQMessage.img_msg(image)
        return super().image_message(image)

    def record_message(self, path):
        if self.mtype == 1:
            from ATRI.message import QQMessage

            return QQMessage.rec_msg(path)
        return super().record_message(path)


class ChannelSendError(RuntimeError):
    """通道内部明确判定发送失败。"""
