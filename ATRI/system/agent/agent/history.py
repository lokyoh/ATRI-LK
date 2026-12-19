import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
from sqlite3 import Error as SQLiteError
from typing import ClassVar

from nonebot.adapters.onebot.v11 import Message
from nonebot.adapters.onebot.v11 import MessageSegment as OnebotMessageSegment

from ATRI.log import log
from ATRI.utils.datetime import now, now_timestamp
from ATRI.utils.limiter import LimitedQueue
from ATRI.utils.model import BaseModel

from ..config import config
from ..llm.model import ModelRequestError
from .context.budget import compress_history
from .database import img_table
from .util import get_name


def _today() -> str:
    """按仓库时区的当天日期，聊天与服务消息的存档都按它分文件。"""
    return now().strftime("%Y-%m-%d")


class ImageHistory:
    def __init__(self):
        self.images: dict[str, list[str]] = {}
        self.image_ids: dict[str, tuple[int, str]] = {}
        self.index = 0

    async def add_image(self, mid, url, file_name, file_size=0):
        """添加图片并调用 IMAGE 模型进行描述"""
        from ATRI.log import log
        from ATRI.system.agent.utils import request

        from ..llm import llm_manager
        from ..llm.contents import LLMContents

        if not llm_manager.has_slot("vision"):
            log.warning("没有配置图片模型")
            return "[图片]"

        text = None
        image_hash = None
        image_size = file_size
        image_bytes = None
        try:
            response = await request.get(url)
            image_bytes = response.content
            image_hash = hashlib.sha256(image_bytes).hexdigest()
            image_size = file_size or len(image_bytes)

            if image_hash in self.image_ids:
                image_id, text = self.image_ids[image_hash]
                self._add_image_reference(mid, image_id, text)
                return f"[图片{image_id}]", text

            if file_name and file_size:
                cached_images = img_table.select(
                    "DESP", {"FILE_NAME": file_name, "FILE_SIZE": file_size}
                )
                if cached_images and cached_images[0][0]:
                    text = cached_images[0][0]
                    img_table.update(
                        {"UPDATE_AT": now_timestamp()},
                        {"FILE_NAME": file_name, "FILE_SIZE": file_size},
                    )
                    log.info(f"使用图片描述缓存：{file_name}")

            if text is None:
                cached_images = img_table.select(
                    "DESP", {"HASH": image_hash, "FILE_SIZE": image_size}
                )
                if cached_images and cached_images[0][0]:
                    text = cached_images[0][0]
                    img_table.update(
                        {"UPDATE_AT": now_timestamp()},
                        {"HASH": image_hash, "FILE_SIZE": image_size},
                    )
                    log.info(f"使用图片哈希描述缓存：{image_hash}")

            if text is not None:
                image_bytes = None
            else:
                from PIL import Image

                # 视觉模型的图片 Token 主要取决于分辨率，统一压缩比仅处理大文件更省 Token。
                with Image.open(io.BytesIO(image_bytes)) as image:
                    image.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
                    compressed_image = io.BytesIO()
                    image.convert("RGB").save(
                        compressed_image,
                        format="JPEG",
                        quality=75,
                        optimize=True,
                    )
                    image_bytes = compressed_image.getvalue()

                import base64

                base64_str = base64.b64encode(image_bytes).decode("utf-8")
                image_base64 = f"data:image/jpeg;base64,{base64_str}"
                contents = LLMContents()
                contents.text(
                    "请用中文描述这张图片的内容。如果有文字，请把文字描述概括出来，请留意其主题，直观感受，输出为一段平文本，请注意不要分点，就输出一段文本"
                )
                contents.image(image_base64)
                try:
                    result = await llm_manager.call_agent(
                        "vision", contents, "Agent-图片识别", app_id="vision"
                    )
                    text = result.content
                    if file_name and image_size and text:
                        try:
                            img_table.insert(
                                {
                                    "FILE_NAME": file_name,
                                    "HASH": image_hash,
                                    "FILE_SIZE": image_size,
                                    "DESP": text,
                                    "UPDATE_AT": now_timestamp(),
                                }
                            )
                        except SQLiteError as e:
                            log.warning(f"保存图片描述缓存失败：{e}")
                except ModelRequestError:
                    text = "图片内容获取失败"
        except Exception as e:
            log.error(f"图片描述失败：{e}")
            text = "图片内容获取失败"
        log.info(f"获取图片描述：{text}")
        if mid is None:
            return f"[图片:{text}]", text
        image_id = self.index
        if image_hash is not None:
            self.image_ids[image_hash] = (image_id, text)
        self._add_image_reference(mid, image_id, text)
        self.index += 1
        return f"[图片{image_id}]", text

    def _add_image_reference(self, mid, image_id: int, text: str) -> None:
        if mid is None:
            return
        self.images.setdefault(mid, []).append(f"图片{image_id}: {text}")

    def remove(self, mid):
        if mid in self.images:
            del self.images[mid]
        active_ids = {
            image.partition(":")[0]
            for images in self.images.values()
            for image in images
        }
        self.image_ids = {
            image_hash: image
            for image_hash, image in self.image_ids.items()
            if f"图片{image[0]}" in active_ids
        }

    def get_history(self):
        image_history = []
        seen_ids = set()
        for images in self.images.values():
            for image in images:
                image_id = image.partition(":")[0]
                if image_id not in seen_ids:
                    seen_ids.add(image_id)
                    image_history.append(image)
        return "\n".join(image_history)

    def get_desc(self, mid):
        return self.images.get(mid, None)


class MessageSegment:
    def __init__(self, msg):
        self.data = msg

    async def get_msg(self, bot):
        return self.data

    def get_msg_str(self):
        return self.data


class AtMessageSegment(MessageSegment):
    def __init__(self, target):
        super().__init__(target)

    async def get_msg(self, bot):
        return f"[@{await get_name(bot, self.data[0], self.data[1])} id:{self.data[0]}]"

    def get_msg_str(self):
        return f"[@{self.data[0]}]"


class ImageMessageSegment(MessageSegment):
    def __init__(self, msg, desp):
        super().__init__({"msg": msg, "desp": desp})

    async def get_msg(self, bot):
        return self.data["msg"]

    def get_msg_str(self):
        return f"[图片:{self.data['desp']}]"


#: 引用消息最多向上解析几层；再深就只保留占位，避免一条引用链把整轮拖住。
REPLY_MAX_DEPTH = 2
#: OneBot ``get_msg`` 的超时；平台慢时宁可没有原文。
REPLY_FETCH_TIMEOUT = 3.0
REPLY_FALLBACK = "[引用了某条消息]"


def _reply_field(data, key, default=None):
    """兼容 pydantic 模型与原始 dict 两种 reply 数据。"""
    if isinstance(data, dict):
        return data.get(key, default)
    return getattr(data, key, default)


def _reply_message_id(segment) -> str:
    data = getattr(segment, "data", None)
    for key in ("id", "message_id", "msg_id"):
        value = _reply_field(data, key)
        if value not in (None, ""):
            return str(value)
    return ""


def _reply_sender_info(data) -> dict | None:
    sender = _reply_field(data, "sender")
    if sender is None:
        return None
    user_id = _reply_field(sender, "user_id") or _reply_field(sender, "id")
    nickname = (
        _reply_field(sender, "card")
        or _reply_field(sender, "nickname")
        or _reply_field(sender, "name")
    )
    if user_id in (None, "") and not nickname:
        return None
    return {"user_id": user_id, "nickname": nickname}


def _as_message(raw):
    """把 ``get_msg`` / reply 段里的原始消息统一成适配器 ``Message``。"""
    if raw is None or isinstance(raw, str | Message):
        return raw
    if isinstance(raw, list):
        try:
            return Message(
                [
                    OnebotMessageSegment(seg["type"], seg.get("data") or {})
                    if isinstance(seg, dict)
                    else seg
                    for seg in raw
                ]
            )
        except Exception as exc:
            log.debug(f"原始消息转换失败：{exc}")
            return None
    return None


def _reply_prefix(sender: dict, self_id, text: str) -> str:
    user_id = str(sender.get("user_id") or "")
    nickname = str(sender.get("nickname") or "某人")
    if user_id and str(self_id) == user_id:
        label = "你"
    elif user_id:
        label = f"{nickname} id:{user_id}"
    else:
        label = nickname
    return f"[回复 {label} [{text}]]"


async def _attach_reply(instance: "LLMMessage", segment, self_id, chat_id) -> None:
    """解析引用段：能直接拿到原文就立刻拼好，否则只记下 id 延迟拉取。

    OneBot 的 reply 段通常只有 ``id``，原文要额外调 ``get_msg``；这一步
    放到 :meth:`LLMMessage.get_message` 里做，避免每条历史消息都同步等平台。
    拿不到时统一退化为 ``[引用了某条消息]``，绝不抛异常。
    """
    data = getattr(segment, "data", None)
    reply_id = _reply_message_id(segment)
    raw = _reply_field(data, "message")
    sender = _reply_sender_info(data)
    if raw and sender is not None:
        try:
            msg = await LLMMessage.create(self_id, _as_message(raw), None, chat_id)
        except Exception as exc:
            log.warning(f"引用消息解析失败：{exc}")
            msg = None
        if msg is not None:
            instance.reply = _reply_prefix(sender, self_id, msg.get_message_str())
            instance.reply_id = reply_id
            return
    if reply_id:
        instance.reply_id = reply_id
        instance.reply_self_id = str(self_id or "")
        instance.reply_chat_id = chat_id
    else:
        instance.reply = REPLY_FALLBACK


async def _fetch_reply_prefix(
    bot, reply_id: str, self_id: str, chat_id, depth: int
) -> str:
    """用 OneBot ``get_msg`` 拉一条引用原文；任何失败都降级为占位。"""
    if bot is None or depth >= REPLY_MAX_DEPTH:
        return REPLY_FALLBACK
    getter = getattr(bot, "get_msg", None)
    if not callable(getter):
        return REPLY_FALLBACK
    try:
        payload = await asyncio.wait_for(
            getter(message_id=int(reply_id)), timeout=REPLY_FETCH_TIMEOUT
        )
    except Exception as exc:
        log.debug(f"拉取引用消息 {reply_id} 失败，降级为占位：{exc}")
        return REPLY_FALLBACK
    if not isinstance(payload, dict):
        dump = getattr(payload, "model_dump", None)
        payload = dump() if callable(dump) else {}
    sender = payload.get("sender") or {}
    raw = payload.get("message") or payload.get("raw_message") or ""
    if not raw:
        return REPLY_FALLBACK
    try:
        msg = await LLMMessage.create(self_id, _as_message(raw), None, chat_id)
        text = await msg.get_message(bot, depth + 1)
    except Exception as exc:
        log.debug(f"引用消息内容解析失败（{reply_id}）：{exc}")
        return REPLY_FALLBACK
    return _reply_prefix(sender, self_id, text)


class LLMMessage:
    def __init__(self, chat_id, message: list | None = None, reply: str = ""):
        self.message = [] if message is None else message
        self.chat_id = chat_id
        self.reply = reply
        #: 引用段只拿到 id 时先记在这里，``get_message`` 里再按需拉原文。
        self.reply_id = ""
        self.reply_self_id = ""
        self.reply_chat_id = chat_id

    async def resolve_reply(self, bot, depth: int = 0) -> str:
        if self.reply:
            return self.reply
        if not self.reply_id:
            return ""
        self.reply = await _fetch_reply_prefix(
            bot,
            self.reply_id,
            self.reply_self_id,
            self.reply_chat_id,
            depth,
        )
        return self.reply

    @classmethod
    async def create(cls, self_id, message: Message | str, mid, chat_id, bot=None):
        instance = cls(chat_id)
        img_count = 0
        if isinstance(message, str):
            instance.message.append(MessageSegment(message))
            return instance
        for segment in message:
            data = segment.data if isinstance(segment.data, dict) else {}
            if segment.type == "text":
                instance.message.append(MessageSegment(data.get("text", "")))
            elif segment.type == "at":
                target = str(data.get("qq", ""))
                if target == "all" or target == "everyone":
                    instance.message.append(MessageSegment("[@全体成员]"))
                else:
                    instance.message.append(AtMessageSegment((target, chat_id)))
            elif segment.type == "face":
                face_text = data.get("raw", {}).get("faceText", "")
                if not face_text:
                    face_id = data.get("id", "")
                    face_text = f"[表情:{face_id}]" if face_id else "[表情]"
                else:
                    face_text = face_text.replace("[", "[表情:", 1)
                instance.message.append(MessageSegment(face_text))
            elif segment.type == "mface":
                summary = data.get("summary") or data.get("emoji_id") or ""
                instance.message.append(
                    MessageSegment(f"[表情:{summary}]" if summary else "[表情]")
                )
            elif segment.type == "image":
                if img_count >= 10:
                    log.warning("图片数量过多，已忽略")
                    continue
                file_name = data.get("file", "")
                url = data.get("url", "")
                file_size = data.get("file_size", 0)
                if url:
                    result, desp = await ChatHistoryManager.get_img_history(
                        chat_id
                    ).add_image(mid, url, file_name, file_size)
                    instance.message.append(ImageMessageSegment(result, desp))
                else:
                    instance.message.append(MessageSegment("[图片]"))
                img_count += 1
            elif segment.type == "record":
                instance.message.append(MessageSegment("[语音]"))
            elif segment.type == "video":
                instance.message.append(MessageSegment("[视频]"))
            elif segment.type == "file":
                file_name = data.get("file") or data.get("name") or ""
                instance.message.append(
                    MessageSegment(f"[文件:{file_name}]" if file_name else "[文件]")
                )
            elif segment.type == "json":
                try:
                    raw_json = data.get("data", "")
                    json_data = (
                        json.loads(raw_json) if isinstance(raw_json, str) else raw_json
                    )
                    meta = (
                        json_data.get("meta", {}) if isinstance(json_data, dict) else {}
                    )
                    detail = next(
                        (
                            meta[key]
                            for key in ("detail_1", "news", "music", "video", "app")
                            if isinstance(meta.get(key), dict)
                        ),
                        {},
                    )
                    title = detail.get("title") or detail.get("desc") or ""
                    url = (
                        detail.get("qqdocurl")
                        or detail.get("jumpUrl")
                        or detail.get("url")
                        or ""
                    )
                    if title == "哔哩哔哩":
                        title = detail.get("desc") or detail.get("qqdocurl") or "视频"
                        instance.message.append(MessageSegment(f"[B站分享:{title}]"))
                    elif title:
                        suffix = f" {url}" if url else ""
                        instance.message.append(
                            MessageSegment(f"[卡片分享:{title}{suffix}]")
                        )
                    else:
                        prompt = (
                            json_data.get("prompt", "")
                            if isinstance(json_data, dict)
                            else ""
                        )
                        instance.message.append(
                            MessageSegment(
                                f"[卡片消息:{prompt}]" if prompt else "[卡片消息]"
                            )
                        )
                except Exception as e:
                    log.warning(f"json消息处理错误：{e}")
                    log.debug(f"消息内容：{segment.data}")
                    instance.message.append(MessageSegment("[卡片消息]"))
            elif segment.type == "xml":
                instance.message.append(MessageSegment("[XML消息]"))
            elif segment.type == "forward":
                content = segment.data.get("content", [])
                if not content:
                    continue
                msg_his = []
                for msg in content:
                    msg_type = msg.get("message_format", "")
                    if msg_type == "array":
                        try:
                            sender = msg["sender"]
                            f_msg = msg["message"]
                            f_msg_obj = Message()
                            for f_msg_seg in f_msg:
                                f_msg_obj.append(
                                    OnebotMessageSegment(
                                        f_msg_seg["type"], f_msg_seg["data"]
                                    )
                                )
                            temp_message = await LLMTempMessage.create(
                                self_id, f_msg_obj, chat_id, sender
                            )
                            msg_his.append(temp_message.get_message_str())
                        except Exception as e:
                            log.warning(f"转发消息处理错误：{e}")
                            log.debug(f"消息内容：{msg}")
                    else:
                        log.info(f"转发存在未支持的类型{msg_type}")
                if msg_his:
                    from ..llm import llm_manager

                    forward_history = "\n".join(msg_his)
                    if llm_manager.has_slot("summary"):
                        try:
                            summary_prompt = (
                                "请总结以下转发消息，保留主要人物、事件和结论，"
                                "输出一段简洁的中文纯文本，不要分点：\n"
                                f"{forward_history}"
                            )
                            summary = await llm_manager.call_agent(
                                "summary",
                                summary_prompt,
                                "Agent-转发总结",
                                app_id="summary",
                            )
                            instance.message.append(
                                MessageSegment(f"[转发消息摘要:{summary.content}]")
                            )
                        except ModelRequestError as e:
                            log.warning(f"转发消息总结失败：{e}")
                            instance.message.append(MessageSegment("[转发消息]"))
                    else:
                        instance.message.append(MessageSegment("[转发消息]"))
            elif segment.type == "share":
                title = data.get("title", "")
                url = data.get("url", "")
                suffix = f" {url}" if url else ""
                instance.message.append(
                    MessageSegment(
                        f"[链接分享:{title}{suffix}]" if title else "[链接分享]"
                    )
                )
            elif segment.type == "music":
                title = data.get("title", "")
                instance.message.append(
                    MessageSegment(f"[音乐分享:{title}]" if title else "[音乐分享]")
                )
            elif segment.type == "location":
                title = data.get("title") or data.get("content") or ""
                lat = data.get("lat", "")
                lon = data.get("lon", "")
                coords = f" {lat},{lon}" if lat and lon else ""
                if title:
                    location_text = f"[位置:{title}{coords}]"
                elif coords:
                    location_text = f"[位置:{coords.strip()}]"
                else:
                    location_text = "[位置]"
                instance.message.append(MessageSegment(location_text))
            elif segment.type == "contact":
                contact_type = data.get("type", "")
                contact_id = data.get("id", "")
                instance.message.append(
                    MessageSegment(f"[推荐联系人:{contact_type} {contact_id}]")
                )
            elif segment.type == "poke":
                instance.message.append(MessageSegment("[戳一戳]"))
            elif segment.type == "shake":
                instance.message.append(MessageSegment("[窗口抖动]"))
            elif segment.type == "dice":
                result = data.get("result", "")
                instance.message.append(
                    MessageSegment(f"[骰子:{result}]" if result else "[骰子]")
                )
            elif segment.type == "rps":
                result = data.get("result", "")
                instance.message.append(
                    MessageSegment(f"[猜拳:{result}]" if result else "[猜拳]")
                )
            elif segment.type == "markdown":
                content = str(data.get("content", "")).strip()
                instance.message.append(
                    MessageSegment(
                        f"[Markdown:{content[:200]}]" if content else "[Markdown]"
                    )
                )
            elif segment.type == "attachment":
                url = data.get("url", "")
                file_name = data.get("filename") or data.get("name") or ""
                label = file_name or url
                instance.message.append(
                    MessageSegment(f"[附件:{label}]" if label else "[附件]")
                )
            elif segment.type == "ark":
                instance.message.append(MessageSegment("[卡片消息]"))
            elif segment.type == "embed":
                title = data.get("title", "")
                instance.message.append(
                    MessageSegment(f"[嵌入消息:{title}]" if title else "[嵌入消息]")
                )
            elif segment.type in {"anonymous", "node", "keyboard", "forum"}:
                if segment.type == "node":
                    instance.message.append(MessageSegment("[合并转发]"))
                continue
            elif segment.type == "atri_reply" or segment.type == "reply":
                await _attach_reply(instance, segment, self_id, chat_id)
            else:
                log.info(f"未支持的消息类型：{segment.type}")
                log.debug(f"消息内容：{segment.data}")
                instance.message.append(MessageSegment(f"[消息类型:{segment.type}]"))
        return instance

    async def get_message(self, bot, depth: int = 0) -> str:
        msgs = [await m.get_msg(bot) for m in self.message]
        str_msg = "".join(msgs)
        prefix = await self.resolve_reply(bot, depth)
        if prefix:
            str_msg = prefix + str_msg
        return str_msg

    def get_message_str(self) -> str:
        msgs = [m.get_msg_str() for m in self.message]
        str_msg = "".join(msgs)
        prefix = self.reply or (REPLY_FALLBACK if self.reply_id else "")
        if prefix:
            str_msg = prefix + str_msg
        return str_msg


class LLMTempMessage(LLMMessage):
    def __init__(self, msg: LLMMessage, sender: dict, self_id: str):
        super().__init__(msg.chat_id, msg.message, msg.reply)
        self.user_id = str(sender["user_id"])
        self.nickname = sender["nickname"]
        self.self_id = self_id

    @classmethod
    async def create(
        cls, self_id, message: Message, chat_id, sender
    ) -> "LLMTempMessage | None":
        msg = await LLMMessage.create(self_id, message, None, chat_id)
        if msg is None:
            return None
        return cls(msg, sender, self_id)

    async def get_message(self, bot) -> str:
        raise RuntimeError("不支持获取动态信息")

    def get_message_str(self) -> str:
        r_s = f"{self.nickname}[id:{self.user_id}]"
        if str(self.self_id) == self.user_id:
            r_s = "你发送了"
        return f"{r_s}: {super().get_message_str()}"


class History:
    now_m_id = 0

    def __init__(self, sender, chat_id):
        self.mid = History.now_m_id
        History.now_m_id += 1
        self.sender = sender
        self.chat_id = chat_id
        self.time = now().strftime("%Y年%m月%d日%a-%H时%M分")
        self.message: LLMMessage | None = None
        self.reply_to_mid: int | None = None

    @classmethod
    async def create(cls, self_id, sender, chat_id, message):
        instance = cls(sender, chat_id)
        instance.message = await LLMMessage.create(
            self_id, message, instance.mid, chat_id
        )
        if instance.message is None or len(instance.message.message) == 0:
            return None
        return instance

    async def get_message(self, bot):
        if self.reply_to_mid is not None:
            return (
                f"你在{self.time}回复[mid:{self.reply_to_mid}]: "
                f"{await self.message.get_message(bot)}"
            )
        # ``sender is None`` 表示**她自己主动说的话**（没有回复对象、没有对话人）。
        # 这类消息不能走 ``get_name``：那是按用户 ID 查昵称，
        # 传 None 会在 ``int(user_id)`` 处直接崩。
        # 主动开口的历史就是这种形状，所以这条分支必须存在。
        if self.sender is None:
            body = await self.message.get_message(bot)
            return f"mid:{self.mid} {self.time} 你主动说: {body}"
        msg = f"mid:{self.mid} {self.time} {await get_name(bot, self.sender, self.chat_id)}[id:{self.sender}]: {await self.message.get_message(bot)}"
        return msg

    def add_response(self, response):
        # 合成上下文（主动开口）不回写：那条 History 不在真实队列里，
        # 回写会产生「你在回复 mid:<合成id>」这种指向不存在消息的记录。
        # 主动开口的历史由 `initiative_start.try_speak` 在发送成功后统一写。
        if getattr(self, "synthetic", False):
            return
        reply_history = History(None, self.chat_id)
        reply_history.reply_to_mid = self.mid
        reply_history.message = LLMMessage(self.chat_id, [MessageSegment(response)])
        ChatHistoryManager.get_history(self.chat_id).add_agent_message(
            reply_history, response
        )


async def get_history_messages(
    bot,
    history_list: list[History],
    fallback_history: list[str],
) -> list[str]:
    messages = list(fallback_history)
    messages.extend([await history.get_message(bot) for history in history_list])
    history_limit = max(0, config.get("max_history") - 1)
    messages = messages[-history_limit:] if history_limit else []
    # 条数控制之后再看 token：30 条长消息照样会顶穿窗口。
    return await compress_history(messages)


class HistoryNode(BaseModel):
    sender: str | int | None
    time: str
    message: str


class HistoryModel(BaseModel):
    count: int = 0
    chat_id: str
    history: list[HistoryNode]


class NoticeNode(BaseModel):
    service: str = ""
    time: str
    message: str


class NoticeModel(BaseModel):
    count: int = 0
    chat_id: str
    notices: list[NoticeNode]


class NoticeLogger:
    """服务消息（签到、投喂、提醒…）的独立记录。

    这些既不是她说的、也不是群友说的，混进聊天历史会挤掉真实对话，
    被记忆总结当成聊天内容，还会让「刚才聊了什么」失真。
    """

    def __init__(self):
        from ..service import plugin

        self.path = plugin.get_path() / "notice"

    def _file(self, chat_id):
        return self.path / str(chat_id) / f"{_today()}.json"

    def _load_today(self, chat_id) -> NoticeModel:
        file_path = self._file(chat_id)
        if not file_path.exists():
            return NoticeModel(chat_id=str(chat_id), notices=[])
        try:
            return NoticeModel.read_from_file(file_path)
        except Exception:
            log.warning(f"读取服务消息失败：{file_path}")
            return NoticeModel(chat_id=str(chat_id), notices=[])

    def add(self, chat_id, text, service="") -> bool:
        body = str(text or "").strip()
        if not body:
            return False
        try:
            file_path = self._file(chat_id)
            file_path.parent.mkdir(parents=True, exist_ok=True)
            model = self._load_today(chat_id)
            model.notices.append(
                NoticeNode(
                    service=str(service or ""),
                    time=now().strftime("%H:%M"),
                    message=body,
                )
            )
            model.count += 1
            model.write_into_file(file_path)
            return True
        except Exception as exc:
            log.debug(f"服务消息写入失败（忽略）：{exc}")
            return False

    def get_recent_messages(self, chat_id, limit: int = 8) -> list[str]:
        """只取今天的：隔天的服务消息对当下对话没有意义。"""
        if limit <= 0:
            return []
        model = self._load_today(chat_id)
        recent = [
            f"{_today()} {node.time} "
            f"{f'[{node.service}] ' if node.service else ''}{node.message}"
            for node in model.notices[-limit:]
        ]
        return recent


class HistoryLogger:
    def __init__(self):
        from ..service import plugin

        self.path = plugin.get_path() / "chat"
        if not self.path.exists():
            self.path.mkdir(parents=True, exist_ok=True)

    def add_history(self, user_id, chat_id, history: History | str):
        file_path = self.path / str(chat_id) / f"{_today()}.json"
        if not file_path.parent.exists():
            file_path.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.exists(file_path):
            history_model = HistoryModel(chat_id=chat_id, history=[])
        else:
            try:
                history_model = HistoryModel.read_from_file(file_path)
            except Exception:
                log.warning(f"读取聊天历史失败：{file_path}")
                history_model = HistoryModel(chat_id=chat_id, history=[])
        h_time = now().strftime("%H:%M")
        if user_id is None:
            history: str
            history_model.history.append(
                HistoryNode(sender=None, time=h_time, message=history)
            )
        else:
            history: History
            history_model.history.append(
                HistoryNode(
                    sender=user_id,
                    time=h_time,
                    message=history.message.get_message_str(),
                )
            )
        history_model.count += 1
        history_model.write_into_file(file_path)

    def get_history(self, chat_id, date: str | None = None):
        if date is None:
            date = _today()
        file_path = self.path / str(chat_id) / f"{date}.json"
        if not os.path.exists(file_path):
            return None
        try:
            history_model = HistoryModel.read_from_file(file_path)
        except Exception as e:
            log.warning(f"读取聊天历史失败：{file_path}: {e}")
            return None
        return history_model

    def get_recent_messages(self, chat_id, limit: int = 20) -> list[str]:
        if limit <= 0:
            return []
        group_path = self.path / str(chat_id)
        if not group_path.exists():
            return []

        recent_messages = []
        for file_path in sorted(group_path.glob("*.json"), reverse=True):
            try:
                history_model = HistoryModel.read_from_file(file_path)
            except Exception as e:
                log.warning(f"读取聊天历史失败：{file_path}: {e}")
                continue
            for node in reversed(history_model.history):
                sender_label = (
                    f"用户{node.sender}" if node.sender is not None else "ATRI"
                )
                recent_messages.append(
                    f"{file_path.stem} {node.time} {sender_label}: {node.message}"
                )
                if len(recent_messages) >= limit:
                    return list(reversed(recent_messages))
        return list(reversed(recent_messages))


class ChatHistory:
    def __init__(self):
        self.history = LimitedQueue(config.get("max_history"))
        self.fallback_history: list[str] = []
        self.fallback_history_loaded = False

    async def add_history(
        self, self_id, user_id, chat_id, message: Message | History
    ) -> History | None:
        if isinstance(message, Message):
            h = await History.create(self_id, user_id, chat_id, message)
            if h is None:
                return None
        else:
            h = message
        history_logger.add_history(user_id, chat_id, h)
        if h := self.history.add(h):
            ChatHistoryManager.remove_history(chat_id, h.mid)
        return h

    def get_history(self) -> list[History]:
        return self.history.get_data()

    def get_last_history(self) -> History:
        return self.history.get_data()[-1]

    def add_reply(self, reply: str):
        self.get_last_history().add_response(reply)

    def add_agent_message(self, history: History, message: str):
        history_logger.add_history(None, history.chat_id, message)
        if removed_history := self.history.add(history):
            ChatHistoryManager.remove_history(history.chat_id, removed_history.mid)


class ChatHistoryManager:
    chat_history: ClassVar[dict[str, ChatHistory]] = {}
    img_history: ClassVar[dict[str, ImageHistory]] = {}

    @classmethod
    def get_history(cls, chat_id) -> ChatHistory:
        if chat_id not in cls.chat_history:
            cls.chat_history[chat_id] = ChatHistory()
        return cls.chat_history[chat_id]

    @classmethod
    def get_img_history(cls, chat_id) -> ImageHistory:
        if chat_id not in cls.img_history:
            cls.img_history[chat_id] = ImageHistory()
        return cls.img_history[chat_id]

    @classmethod
    def remove_history(cls, chat_id, mid):
        i_h = cls.get_img_history(chat_id)
        i_h.remove(mid)


history_logger = HistoryLogger()
notice_logger = NoticeLogger()


# `group_id` 缺失时的占位值。签到等服务的写法是
# `str(getattr(event, "group_id", None))`，私聊会得到字符串 "None"——
# 直接当键会在 `data/plugins/agent/chat/None/` 下落一个假目录。
_INVALID_CHAT_IDS = frozenset({"", "none", "null", "undefined"})


def _normalize_chat_id(chat_id) -> str:
    """把各种来源的 chat_id 归一成合法字符串。非法时返回空串。"""
    text = str(chat_id).strip() if chat_id is not None else ""
    return "" if text.lower() in _INVALID_CHAT_IDS else text


def _as_name_set(values) -> set[str]:
    """把配置里的名单转成字符串集合，跳过空项。"""
    if not values:
        return set()
    try:
        return {str(v).strip() for v in values if str(v).strip()}
    except Exception:
        return set()


def effective_chat_whitelist() -> set[str]:
    """当前**实际生效**的聊天白名单（三份取并集，受开关控制）。

    三份来源：

    1. Agent 自己的 `agent_chat_whitelist`——总是生效；
    2. `聊天` 插件的 `whit_list`——仅当 `chat_switch` 打开时计入；
    3. `聊天` 插件的 `proactively_chat_whit_list`——仅当 `proactively_chat`
       打开时计入。

    **为什么要看开关**：开关关掉时那份名单本来就不会触发 Agent 聊天，
    若仍按名单记录，就会出现「开关关了、历史还在长」——用户以为关干净了，
    实际磁盘和 Token 都在消耗。

    读不到外部插件配置时按空集处理：白名单读失败最多少记一条，
    抛异常会让调用方（签到等服务）失败，代价不对等。
    """
    allowed: set[str] = set()
    with contextlib.suppress(Exception):
        allowed |= _as_name_set(config.get("agent_chat_whitelist"))
    try:
        from ATRI.configs.plugin_config import PluginConfig

        lk_cfg = PluginConfig.get_config("聊天")
        if lk_cfg is not None:
            if lk_cfg.get("chat_switch"):
                allowed |= _as_name_set(lk_cfg.get("whit_list"))
            if lk_cfg.get("proactively_chat"):
                allowed |= _as_name_set(lk_cfg.get("proactively_chat_whit_list"))
    except Exception as exc:
        log.debug(f"读取聊天插件白名单失败（按空处理）：{exc}")
    return allowed


def in_chat_whitelist(chat_id) -> bool:
    """这个会话是否允许记录聊天历史。"""
    normalized = _normalize_chat_id(chat_id)
    if not normalized:
        return False
    return normalized in effective_chat_whitelist()


def log_service_message(chat_id, text, service: str = "") -> bool:
    """把一条**服务发出**的消息记进服务消息记录（不进聊天历史）。

    服务（签到/投喂等）在发送成功后调用。返回是否真的记录了。

    为什么单独存：这些话既不是她说的、也不是群友说的。混进聊天历史会
    挤掉真实对话、被记忆总结当成聊天内容，还会让「刚才聊了什么」失真。
    它只在思考时作为旁注注入，不参与去重、不参与记忆总结。

    四步，任一不过就返回 False：chat_id 归一化、白名单检查、
    文本去空白、写 notice 流水。**失败只记 debug**——记录是旁路，
    不能因为它让服务本身报错。
    """
    normalized = _normalize_chat_id(chat_id)
    if not normalized:
        return False
    body = str(text or "").strip()
    if not body:
        return False

    try:
        if not in_chat_whitelist(normalized):
            return False
    except Exception:
        return False

    return notice_logger.add(normalized, body, service=service)


def _service_notice_limit() -> int:
    """运行时读取注入条数，让 WebUI 配置立即生效。"""
    try:
        return max(0, min(50, int(config.get("max_service_notices") or 0)))
    except Exception:
        return 0


def recent_service_messages(chat_id, limit: int | None = None) -> list[str]:
    """取最近的服务消息，供思考提示词作为旁注使用。

    `limit` 缺省时读配置项 ``max_service_notices``；设 0 表示不注入。
    """
    normalized = _normalize_chat_id(chat_id)
    if not normalized:
        return []
    count = _service_notice_limit() if limit is None else max(0, int(limit))
    if count <= 0:
        return []
    try:
        return notice_logger.get_recent_messages(normalized, count)
    except Exception as exc:
        log.debug(f"读取服务消息失败（按空处理）：{exc}")
        return []


def readable_history_text(text: str) -> str:
    """把可能含 CQ 码的文本转成历史里能读的样子。

    她发 md 时发出去的是图片段，`str()` 之后是 `[CQ:image,file=xxx.png]`
    或一长串 base64。这种内容进历史毫无意义，模型读不懂，还占上下文。
    """
    body = str(text or "").strip()
    if not body:
        return ""
    if body.startswith("[CQ:") or body.startswith("base64://"):
        if "image" in body[:20]:
            return "[发了一张图]"
        if "record" in body[:20]:
            return "[发了一条语音]"
        return "[发了一条富媒体消息]"
    return re.sub(r"\[CQ:[^\]]*\]", "[富媒体]", body)


def record_agent_speech(chat_id: str, texts: str | list[str]) -> None:
    """把她自己说出的话写进聊天历史。

    主动开口与定时任务走这条路径：没有对话人，`reply_to_mid` 留空，
    多条时逐条记录（历史里应看到「诶」「你回来啦」是两条，不是拼成一句）。
    不记录的话，她下一轮不知道自己刚说过什么，会重复提同一件事。

    失败只记 warning——记录是旁路，不能因为写盘失败影响已发出的消息。
    """
    if isinstance(texts, str):
        texts = [texts]
    for raw in texts:
        text = readable_history_text(raw)
        if not text:
            continue
        try:
            reply = History(None, chat_id)
            reply.message = LLMMessage(chat_id, [MessageSegment(text)])
            ChatHistoryManager.get_history(chat_id).add_agent_message(reply, text)
        except Exception as exc:
            log.warning(f"她自己说的话写入历史失败（消息已发出，忽略）：{exc}")


def extract_plain_text(message) -> str:
    """从消息里取出纯文本，用于写历史。

    历史是给模型读的，`[CQ:image,file=xxx.jpg]` 这类段对它没有意义，
    还会浪费 Token。取不到文本（纯图片/纯表情）时返回空串。
    """
    if message is None:
        return ""
    try:
        if hasattr(message, "extract_plain_text"):
            return str(message.extract_plain_text() or "").strip()
    except Exception:
        pass
    return str(message or "").strip()
