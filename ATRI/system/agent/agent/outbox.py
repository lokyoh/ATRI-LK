from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ATRI.adapter.channel import (
    NOT_SENT,
    SENT,
    SendOutcome,
    SendResult,
    outcome_of,
    unknown,
)
from ATRI.exceptions import str_traceback
from ATRI.log import log

from .reply_pipeline import dedupe
from .telemetry import telemetry

#: 单轮最多排队的聊天输出条数。超过后拒绝新的 say / md / face。
DEFAULT_MAX_QUEUE = 10

#: 条间自然停顿（秒），避免像机器人连发。
DEFAULT_INTER_MESSAGE_DELAY = 0.4

#: 出站装饰器：``fn(job, messages) -> messages | None``，可同步可异步。
#: 插件/功能通过 :func:`register_outbound_decorator` 挂进来；内置的内容检查、
#: @ 与前缀在装饰器之前执行（S2）。新实现统一走 :mod:`ATRI.hooks` 的
#: ``message.before_send``，这里只保留旧的调用签名兼容。
_OUTBOUND_DECORATORS: list[tuple[Callable[[Any, list[str]], Any], Any]] = []


def register_outbound_decorator(fn: Callable[[Any, list[str]], Any]) -> None:
    """注册一个出站装饰器；返回 ``None`` 表示不修改。"""
    if any(existing is fn for existing, _ in _OUTBOUND_DECORATORS):
        return
    from ATRI import hooks as atri_hooks

    def _bridge(ctx):
        return fn(ctx.meta.get("job"), list(ctx.messages))

    handle = atri_hooks.register(
        atri_hooks.HOOK_BEFORE_SEND,
        _bridge,
        owner="__outbound__",
    )
    _OUTBOUND_DECORATORS.append((fn, handle))


def clear_outbound_decorators() -> None:
    for _, handle in _OUTBOUND_DECORATORS:
        handle.unsubscribe()
    _OUTBOUND_DECORATORS.clear()


def _voice_enabled() -> bool:
    """语音回复总开关；配置层未就绪时按默认允许。"""
    try:
        from ..config import config

        value = config.get("tts_enabled")
    except Exception:
        return True
    return True if value is None else bool(value)


class OutboxFullError(RuntimeError):
    """队列已满，本轮发言过多。"""


@dataclass
class ReplyJob:
    """一条待渲染/发送的聊天输出。"""

    kind: str
    """text / markdown / face / exact"""

    intent: str = ""
    tone: str = ""
    count: int = 1
    at: bool = False
    voice: bool = False
    """模型是否要求这条回复再配一条语音；由 `say` / `md` 的 `voice` 参数决定。"""
    payload: dict = field(default_factory=dict)
    exact_text: str = ""
    name: str = "say"
    """规范功能名，供 telemetry 使用"""

    legacy_name: str = ""
    data: Any = None
    """``FunctionCallingData``：sender / chat_id / history / bot"""

    seq: int = 0
    """模型输出顺序"""


@dataclass
class ChatOutbox:
    """每个回合一个队列 + 一个 worker，保证输出顺序。"""

    ctx: Any = None
    """``ChatContext``；由 thinking 在创建 Outbox 时传入"""
    recent: list[str] | None = None
    """最近已发送文本，供跨条去重"""
    max_queue: int = DEFAULT_MAX_QUEUE
    job_timeout: float = 60.0
    inter_message_delay: float = DEFAULT_INTER_MESSAGE_DELAY
    parallel_render: bool = False
    """并行渲染：一次取多条排队任务同时交给 Chat 模型，发送仍严格保序"""
    max_parallel_render: int = 2
    """并行渲染同时进行的条数（1-3）"""
    _queue: asyncio.Queue[ReplyJob] = field(default_factory=asyncio.Queue, init=False)
    _worker: asyncio.Task | None = field(default=None, init=False)
    _idle: asyncio.Event = field(default_factory=asyncio.Event, init=False)
    _feedback: list[str] = field(default_factory=list, init=False)
    _sent: list[str] = field(default_factory=list, init=False)
    _submitted: int = field(default=0, init=False)
    _done: int = field(default=0, init=False)
    _closed: bool = field(default=False, init=False)
    _current_sender: Any = field(default=None, init=False)
    _quoted: bool = field(default=False, init=False)
    """本轮是否已经发过引用回复；引用只挂在第一条输出上。"""
    _voice_tasks: set[asyncio.Task] = field(default_factory=set, init=False)
    """在途的语音合成任务；文字先发，语音后台合成，`drain()` 统一收尾。"""

    def __post_init__(self) -> None:
        self._idle.set()

    # ---- 只读状态 ----

    @property
    def submitted_count(self) -> int:
        """本回合投递过的输出条数（含尚未执行的）。"""
        return self._submitted

    @property
    def done_count(self) -> int:
        return self._done

    @property
    def pending(self) -> int:
        return self._submitted - self._done

    @property
    def sent(self) -> list[str]:
        """本回合已经真正发出去的文本。"""
        return list(self._sent)

    # ---- 投递 ----

    async def submit(self, job: ReplyJob) -> None:
        """入队并立即返回；worker 在后台按 FIFO 渲染并发送。"""
        if self._closed:
            raise OutboxFullError("本轮聊天已结束，不能再投递输出")
        if self._queue.qsize() >= self.max_queue:
            telemetry.outbox(
                action="full",
                chat_id=str(getattr(job.data, "chat_id", "") or ""),
                pending=self.pending,
                sent=len(self._sent),
            )
            raise OutboxFullError("本轮发言过多，已忽略")
        self._submitted += 1
        self._idle.clear()
        await self._queue.put(job)
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="atri-chat-outbox")

    async def _run(self) -> None:
        try:
            while True:
                jobs = [await self._queue.get()]
                if self.parallel_render and self.max_parallel_render > 1:
                    # 一次多取几条：渲染可以并发，发送仍在上面的 for 里按序执行。
                    while len(jobs) < self.max_parallel_render:
                        try:
                            jobs.append(self._queue.get_nowait())
                        except asyncio.QueueEmpty:
                            break
                try:
                    await self._execute_batch(jobs)
                finally:
                    for _ in jobs:
                        self._queue.task_done()
                    if self._queue.empty():
                        self._idle.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - 兜底，worker 不应静默死掉
            log.error(f"聊天输出队列异常退出:{str_traceback(exc)}")
            self._feedback.append("上一条消息没有发出去")
        finally:
            self._idle.set()

    async def _execute_batch(self, jobs: list[ReplyJob]) -> None:
        """按批执行：``parallel_render`` 时先并发渲染，再逐条按序发送。"""
        if len(jobs) == 1 or not self.parallel_render:
            for job in jobs:
                await self._execute(job)
            return
        targets = [job for job in jobs if job.kind != "exact"]
        rendered: dict[int, Any] = {}
        if targets:
            limit = max(1, min(3, int(self.max_parallel_render)))
            semaphore = asyncio.Semaphore(limit)

            async def render_one(job: ReplyJob):
                async with semaphore:
                    try:
                        return await asyncio.wait_for(
                            self._render(job), timeout=self.job_timeout
                        )
                    except Exception as exc:
                        # 渲染失败不在这里吞掉语义：交给 ``_execute`` 走正常的
                        # 超时/失败分支（它会再尝试一次并最终降级为 intent）。
                        log.debug(f"并行渲染 {job.name} 未完成：{exc}")
                        return None

            results = await asyncio.gather(*(render_one(job) for job in targets))
            rendered = {
                id(job): result
                for job, result in zip(targets, results, strict=True)
                if result is not None
            }
        for job in jobs:
            await self._execute(job, rendered.get(id(job)))

    # ---- 执行 ----

    async def _execute(self, job: ReplyJob, rendered: Any = None) -> None:
        started = time.perf_counter()
        completed = False
        sent_ok = False
        self._current_sender = job.data.sender if job.data is not None else None
        try:
            if job.kind == "exact":
                result = await self._send_exact(job)
            else:
                if rendered is None:
                    rendered = await asyncio.wait_for(
                        self._render(job), timeout=self.job_timeout
                    )
                result = await self._send_rendered(job, rendered)
            outcome = outcome_of(result)
            sent_ok = outcome is SendOutcome.SENT
            if sent_ok:
                telemetry.tool(
                    name=job.name,
                    legacy_name=job.legacy_name or None,
                    ok=True,
                    duration=time.perf_counter() - started,
                )
            else:
                error = getattr(result, "error", "") or outcome.value
                # 只有确认失败才提示「没发出去」；未知状态不能断言对方没收到。
                if outcome is SendOutcome.UNKNOWN:
                    self._feedback.append("上一条消息可能没有发出，状态未知")
                    telemetry.outbox(
                        action="unknown",
                        chat_id=str(getattr(job.data, "chat_id", "") or ""),
                        pending=self.pending,
                        sent=len(self._sent),
                        reason=error[:200],
                    )
                else:
                    self._feedback.append("上一条消息没有发出去")
                    telemetry.outbox(
                        action="failed",
                        chat_id=str(getattr(job.data, "chat_id", "") or ""),
                        pending=self.pending,
                        sent=len(self._sent),
                        reason=error[:200],
                    )
                telemetry.tool(
                    name=job.name,
                    legacy_name=job.legacy_name or None,
                    ok=False,
                    duration=time.perf_counter() - started,
                    error=error,
                )
            completed = True
        except TimeoutError:
            log.warning(f"聊天输出 {job.name} 超时（{self.job_timeout}s）")
            self._feedback.append("上一条消息没有发出去")
            telemetry.outbox(
                action="timeout",
                chat_id=str(getattr(job.data, "chat_id", "") or ""),
                pending=self.pending,
                sent=len(self._sent),
            )
            telemetry.tool(
                name=job.name,
                legacy_name=job.legacy_name or None,
                ok=False,
                duration=time.perf_counter() - started,
                error="timeout",
            )
            completed = True
        except Exception as exc:
            log.warning(f"聊天输出 {job.name} 失败:{str_traceback(exc)}")
            self._feedback.append("上一条消息没有发出去")
            telemetry.outbox(
                action="failed",
                chat_id=str(getattr(job.data, "chat_id", "") or ""),
                pending=self.pending,
                sent=len(self._sent),
                reason=str(exc)[:200],
            )
            telemetry.tool(
                name=job.name,
                legacy_name=job.legacy_name or None,
                ok=False,
                duration=time.perf_counter() - started,
                error=str(exc),
            )
            completed = True
        finally:
            self._trace_span(
                "send",
                (time.perf_counter() - started) * 1000,
                ok=sent_ok,
                detail=job.name,
            )
            if completed:
                self._done += 1

    @staticmethod
    def _trace_span(
        name: str, duration_ms: float, *, ok: bool, detail: str = ""
    ) -> None:
        try:
            from ATRI import trace

            recorder = trace.current()
            if recorder is not None:
                recorder.add_span(name, duration_ms, ok=ok, detail=detail)
        except Exception:
            pass

    async def _render(self, job: ReplyJob):
        started = time.perf_counter()
        from ..brain.chat_model import (
            ChatModel,
            ChatRenderRequest,
            build_context,
        )

        request = ChatRenderRequest(
            kind=job.kind,
            intent=job.intent,
            tone=job.tone,
            count=job.count,
            at=job.at,
            payload=dict(job.payload),
            seq=job.seq,
        )
        ctx = self.ctx or build_context(
            chat_id=str(getattr(job.data, "chat_id", "") or "")
        )
        rendered = await ChatModel.render(request, ctx)
        telemetry.chat_render(
            kind=job.kind,
            degraded=rendered.degraded,
            seq=job.seq,
            chat_id=str(getattr(job.data, "chat_id", "") or ""),
            chars=len("".join(rendered.messages)) if rendered.messages else 0,
            duration=time.perf_counter() - started,
        )
        return rendered

    # ---- 发送 ----

    @staticmethod
    def _merge_results(results: list[Any]) -> SendResult:
        """把多条消息的结果合成一个：未知 > 失败 > 成功。"""
        if not results:
            return SENT
        outcomes = [outcome_of(item) for item in results]
        if SendOutcome.UNKNOWN in outcomes:
            error = next(
                (
                    getattr(item, "error", "")
                    for item in results
                    if outcome_of(item) is SendOutcome.UNKNOWN
                ),
                "",
            )
            return unknown(error)
        if SendOutcome.NOT_SENT in outcomes:
            error = next(
                (
                    getattr(item, "error", "")
                    for item in results
                    if outcome_of(item) is SendOutcome.NOT_SENT
                ),
                "",
            )
            return SendResult(SendOutcome.NOT_SENT, error=error)
        return SENT

    @staticmethod
    def _config_value(key: str, default: Any) -> Any:
        try:
            from ..config import config

            value = config.get(key)
        except Exception:
            return default
        return default if value is None else value

    def _trace_note(self, action: str, detail: str) -> None:
        try:
            from ATRI import trace

            recorder = trace.current()
            if recorder is not None:
                recorder.note("outbound", action, detail=detail)
        except Exception:
            pass

    def _banned_word(self, text: str) -> str:
        words = self._config_value("outbound_banned_words", [])
        if not isinstance(words, list):
            return ""
        body = str(text or "").casefold()
        for word in words:
            token = str(word or "").strip()
            if token and token.casefold() in body:
                return token
        return ""

    async def _decorate_text(self, job: ReplyJob, messages: list[str]) -> list[str]:
        """内置出站装饰：内容检查 → 前缀 → 插件装饰器（S2）。

        @ 不在这里处理：它只是发送时的平台动作，不能写进历史（否则历史里
        会记成「@了对方」的消息段，下一轮模型会以为自己在复读）。

        每一步只在配置/参数命中时生效；命中内容检查会整条替换成兜底文案，
        并往当前 trace 里记一条 ``outbound`` 事件。
        """
        cleaned = [str(item) for item in messages if str(item or "").strip()]
        if not cleaned:
            return []

        joined = " ".join(cleaned)
        word = self._banned_word(joined)
        if word:
            fallback = (
                str(
                    self._config_value("outbound_fallback_text", "这个话题我不能聊。")
                ).strip()
                or "这个话题我不能聊。"
            )
            self._trace_note("banned_word", f"命中「{word}」，已替换为兜底文案")
            return [fallback]

        prefix = str(self._config_value("outbound_prefix", "") or "").strip()
        if prefix and cleaned:
            cleaned[0] = prefix + cleaned[0]
            self._trace_note("prefix", f"已添加前缀「{prefix}」")

        from ATRI import hooks as atri_hooks
        from ATRI import trace as atri_trace

        recorder = atri_trace.current()
        data = getattr(job, "data", None)
        ctx = atri_hooks.OutgoingContext(
            messages=list(cleaned),
            target=str(getattr(data, "chat_id", "") or ""),
            source="agent",
            trace_id=recorder.trace_id if recorder is not None else "",
            meta={"job": job},
            recorder=recorder,
        )
        cleaned = await atri_hooks.dispatch_before_send(ctx)
        return cleaned

    async def _decorate_document(self, job: ReplyJob, document: str) -> list[str]:
        """Markdown / 逐字文本共用的装饰：内容检查、前缀与插件装饰器。"""
        return await self._decorate_text(job, [document])

    async def _send_rendered(self, job: ReplyJob, rendered) -> SendResult:
        if rendered.kind == "text":
            messages = dedupe(list(rendered.messages), job.data.chat_id)
            if not messages and job.intent:
                from .reply_pipeline import sanitize, split

                messages = dedupe(split(sanitize(job.intent)), job.data.chat_id)
            if not messages and rendered.messages:
                # 全被当成复读丢掉了。必须回一句：否则模型以为已经说了，
                # 下一轮还会重复同一件事，而玩家这边一条都没收到。
                self._feedback.append("这条与你刚说过的话太像，已跳过，没有发出")
            return await self._send_text(job, messages)
        if rendered.kind == "markdown":
            return await self._send_markdown(job, rendered.markdown)
        if rendered.kind == "face":
            return await self._send_face(job, rendered.face)
        return NOT_SENT

    @staticmethod
    def _with_quote(payload, reply_id):
        """给第一条输出加引用段（仅 OneBot）；失败时原样返回。"""
        try:
            from ATRI.message import MessageBuilder

            builder = MessageBuilder().reply(int(reply_id))
            if isinstance(payload, str):
                builder.text(payload)
            else:
                for segment in payload:
                    builder.append(segment)
            return builder
        except Exception as exc:
            log.debug(f"构造引用回复失败，本条不带引用：{exc}")
            return payload

    async def _send_text(
        self, job: ReplyJob, messages: list[str], *, decorated: bool = False
    ) -> SendResult:
        data = job.data
        sender = data.sender
        history = data.current_history
        if not decorated:
            messages = await self._decorate_text(job, messages)
        if not messages:
            return NOT_SENT
        results: list[Any] = []
        for index, message in enumerate(messages):
            text = message
            payload = text
            if not decorated and index == 0 and job.at:
                try:
                    from .function_shared import _with_mention

                    payload = _with_mention(text, data.mention_target, data.mtype)
                    self._trace_note("mention", "已按模型要求 @ 对方")
                except Exception as exc:
                    log.debug(f"出站 @ 失败（忽略）：{exc}")
            quoted = False
            reply_id = str(getattr(data, "reply_to_message_id", "") or "")
            if (
                not decorated
                and index == 0
                and not self._quoted
                and reply_id
                and getattr(data, "mtype", 0) == 0
                and bool(self._config_value("quote_on_reply", False))
            ):
                payload = self._with_quote(payload, reply_id)
                quoted = True
                self._trace_note("quote", f"首条输出引用消息 {reply_id}")
            result = await sender.send(payload)
            results.append(result)
            if outcome_of(result) is not SendOutcome.SENT:
                break
            if quoted:
                self._quoted = True
            self._sent.append(text)
            self._feedback.append(f"你刚才对群里说：「{text}」")
            if history is not None:
                history.add_response(text)
            # 文字先发；语音是模型点名要的附加项，慢也不该拖住后面的消息。
            last = index == len(messages) - 1
            if last and job.voice:
                self._schedule_tts(text, sender)
            if index < len(messages) - 1 and self.inter_message_delay > 0:
                await asyncio.sleep(self.inter_message_delay)
        return self._merge_results(results)

    def _schedule_tts(self, text: str, sender: Any = None) -> None:
        """把语音丢到后台：文字已经发出去了，合成慢不该拖住后续消息。

        能不能发语音由通道自己声明（``can_send_record``）：OneBot 用
        ``record`` 段，QQ 官方群聊/C2C 用 ``file_audio``（适配器上传成文件）。
        回合结束时 `drain()` 会等这些任务收尾，所以在放音期间仍算「这一轮」。
        """
        body = str(text or "").strip()
        if not body or body.startswith("[CQ:"):
            return
        sender = sender or self._sender()
        if sender is None:
            return
        can_record = getattr(sender, "can_send_record", None)
        if not callable(can_record) or not can_record():
            return
        if not _voice_enabled():
            return
        task = asyncio.create_task(self._speak(body, sender), name="atri-chat-voice")
        self._voice_tasks.add(task)
        task.add_done_callback(self._voice_tasks.discard)

    async def _speak(self, text: str, sender: Any) -> None:
        """合成并发送一条语音；任何失败都只记 debug，不影响已经发出的文字。"""
        try:
            from ..llm.tts import generate_audio

            file = await generate_audio(text)
            if file is None:
                return
            await sender.send_record(file)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug(f"TTS 发送失败（忽略）：{str_traceback(exc)}")

    def _sender(self):
        return self._current_sender

    async def _send_markdown(self, job: ReplyJob, payload: dict) -> SendResult:
        from .function_calling_utils import send_markdown_document

        data = job.data
        history = data.current_history
        body = str(payload.get("body") or "").strip()
        if not body:
            return NOT_SENT
        title = str(payload.get("title") or "").strip()
        document = f"# {title}\n\n{body}" if title else body
        decorated = await self._decorate_document(job, document)
        if not decorated:
            return NOT_SENT
        if decorated[0] != document:
            # 内容检查命中或前缀修改：按普通文本发，避免再把原文写进卡片。
            return await self._send_text(job, decorated, decorated=True)

        document = decorated[0]
        md_file, result = await send_markdown_document(
            data, {"title": title, "body": body}, apply_hooks=False
        )
        if outcome_of(result) is not SendOutcome.SENT:
            return result
        self._sent.append(f"{title}\n{body}".strip())
        if history is not None:
            history.add_response(f"[md:{md_file}]")
        self._feedback.append(f"你刚才发了一张卡片：「{title or body[:20]}」")
        if job.voice:
            self._schedule_tts(body, data.sender)
        return result

    async def _send_face(self, job: ReplyJob, payload: dict) -> SendResult:
        from .memes import FaceManager

        data = job.data
        sender = data.sender
        history = data.current_history
        face_id = str(payload.get("id") or "").strip()
        if not face_id:
            return NOT_SENT
        face_path = FaceManager.get_face_path(face_id)
        if not face_path:
            log.debug(f"表情 {face_id} 不可用，已丢弃")
            return NOT_SENT
        results: list[Any] = [await sender.send_image(face_path)]
        if outcome_of(results[0]) is SendOutcome.SENT:
            self._sent.append(f"[face:{face_id}]")
            if history is not None:
                history.add_response(f"[表情:{face_id}]")
            self._feedback.append(f"你刚才发了一个表情（{face_id}）")
        text = str(payload.get("text") or "").strip()
        if text:
            decorated = await self._decorate_text(job, [text])
            if decorated:
                results.append(await self._send_text(job, decorated, decorated=True))
        return self._merge_results(results)

    async def _send_exact(self, job: ReplyJob) -> SendResult:
        data = job.data
        sender = data.sender
        history = data.current_history
        text = str(job.exact_text or "").strip()
        if not text:
            return NOT_SENT
        decorated = await self._decorate_text(job, [text])
        if not decorated:
            return NOT_SENT
        text = decorated[0]
        payload = text
        if job.at:
            from .function_shared import _with_mention

            payload = _with_mention(text, data.mention_target, data.mtype)
        result = await sender.send(payload)
        if outcome_of(result) is not SendOutcome.SENT:
            return result
        self._sent.append(text)
        self._feedback.append(f"你刚才对群里说：「{text}」")
        if history is not None:
            history.add_response(text)
        if job.voice:
            self._schedule_tts(text, sender)
        return result

    # ---- 排空 / 收尾 ----

    async def drain(self, timeout: float = 30.0) -> None:
        """等待队列排空；超时则取消剩余任务。

        语音是后台任务：文字发完可能语音还在合成，也要一起等，
        否则回合结束后队列关闭，音频就永远发不出去。
        """
        if self._worker is None and not self._voice_tasks:
            return
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
            if self._voice_tasks:
                await asyncio.wait_for(
                    asyncio.gather(*self._voice_tasks, return_exceptions=True), timeout
                )
        except TimeoutError:
            log.warning(f"聊天输出队列排空超时（{timeout}s），取消剩余任务")
            self._feedback.append("上一条消息没有发出去")
        finally:
            await self.close()
            telemetry.outbox(
                action="drained",
                pending=self.pending,
                sent=len(self._sent),
            )

    def poll_feedback(self) -> list[str]:
        """取走「已经说了什么 / 发送失败」，交给下一轮思考。"""
        notes = list(self._feedback)
        self._feedback.clear()
        return notes

    async def close(self) -> None:
        """关闭队列并取消未完成的 worker。可重复调用。"""
        self._closed = True
        for task in list(self._voice_tasks):
            task.cancel()
        self._voice_tasks.clear()
        worker = self._worker
        self._worker = None
        if worker is None or worker.done():
            return
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # pragma: no cover - 清理阶段不再抛
            log.debug(f"关闭聊天输出队列时忽略异常：{exc}")
