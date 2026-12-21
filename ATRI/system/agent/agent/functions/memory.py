"""记忆与检索：联网搜索、写记忆、读写自我记忆。"""

from typing import ClassVar

from ATRI.utils.datetime import now

from ...config import config
from ...utils import log, request
from ..function_calling import (
    EnableCheck,
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
)
from ..function_permission import FunctionScope
from ..function_shared import _embedding_optional
from ..memory.manage import memory_manager
from ..memory.persona import strip_timestamp, tag_emotion
from ..user import add_self_memory, get_user_info, save_user_info

USER_MEMORY_LIMIT = 11
"""单个对话人「临时长期记忆」的条数上限，每轮整段进提示词。"""

SELF_MEMORY_LIMIT = 8
"""亚托莉自我记忆的条数上限。"""


class SearchFunctionCalling(FunctionCalling):
    function_name = "search"
    scope = FunctionScope.CHAT
    description = "搜索网络上的信息，并到一个总结性回答"
    args: ClassVar = [
        FunctionCallingArg(name="query", _type="str", description="搜索关键词")
    ]

    @classmethod
    def can_enable(cls) -> EnableCheck:
        if not config.get("search.enable"):
            return EnableCheck(available=False, reason="未启用联网搜索")
        provider = str(config.get("search.provider") or "").strip().lower()
        if provider != "tavily":
            return EnableCheck(
                available=False, reason=f"暂不支持搜索服务 {provider or '(空)'}"
            )
        if not config.get("search.api_key"):
            return EnableCheck(available=False, reason="未配置搜索 API 密钥")
        return EnableCheck()

    @staticmethod
    async def call(data: FunctionCallingData):
        query = data.data.get("query", "")
        if not query:
            return "请提供搜索关键词"
        try:
            url = "https://api.tavily.com/search"
            response = await request.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {config.get('search.api_key')}",
                },
                json={
                    "query": query,
                    "include_answer": "advanced",
                    "search_depth": "basic",
                    "chunks_per_source": 1,
                    "country": "china",
                },
            )
            if response.status_code == 200:
                resp = response.json()
                log.info(f"{query} 搜索结果：\n{resp['answer']}")
                return resp["answer"]
            error_msg = f"搜索失败，状态码：{response.status_code}"
            log.warning(error_msg)
            return error_msg
        except Exception as e:
            error_msg = f"搜索出错：{e}"
            log.error(error_msg)
            return error_msg


class MemoryChangeFunctionCalling(FunctionCalling):
    function_name = "remember"
    aliases = ("memory_change",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = True
    description = f"更改你对用户的临时长期记忆，该记忆存在数量上限{USER_MEMORY_LIMIT}"
    args: ClassVar = [
        FunctionCallingArg(
            name="mem",
            _type="str",
            description="新增记忆临时长期记忆,超出上限则先入先出,不要添加时间戳,直接输出记忆内容,可选",
        ),
        FunctionCallingArg(
            name="emotion",
            _type="float",
            description=(
                "这条记忆对你的情绪冲击，-1.0 到 1.0。被冒犯/难过取负，"
                "被夸/开心取正，普通信息接近 0。越强的事你记得越久，可选"
            ),
        ),
        FunctionCallingArg(
            name="del",
            _type="str",
            description="要忘掉的记忆内容（原样片段即可），请积极删除无用与过期的记忆,可选",
        ),
    ]

    can_enable = staticmethod(_embedding_optional)

    @staticmethod
    async def call(data: FunctionCallingData):
        mem = data.data.get("mem")
        unwanted = str(data.data.get("del") or "").strip()
        emotion = data.data.get("emotion")
        user_info = get_user_info(data.sender_id)
        msg = []
        if mem:
            try:
                value = float(emotion or 0.0)
            except (TypeError, ValueError):
                value = 0.0
            stamped = f"{now().strftime('%Y年%m月%d日%a-%H时%M分')} {mem}"
            user_info.memory.append(tag_emotion(stamped, value))
            overflow = len(user_info.memory) - USER_MEMORY_LIMIT
            if overflow > 0:
                del user_info.memory[:overflow]
                msg.append(f"新增记忆成功（超出上限，已遗忘最早 {overflow} 条）")
            else:
                msg.append("新增记忆成功")
            log.debug(
                f"用户 {data.sender_id} 新增记忆：{now().strftime('%Y年%m月%d日%a-%H时%M分')} {mem} (情绪 {value:+.2f})"
            )
        if unwanted:
            # 按内容删：模型看得见记忆正文，看不见列表下标。
            if len(unwanted) < 2:
                msg.append("删除片段至少 2 个字，避免误删；这次没有删除")
            else:
                kept = [
                    item
                    for item in user_info.memory
                    if unwanted not in strip_timestamp(item)
                ]
                removed = len(user_info.memory) - len(kept)
                user_info.memory = kept
                log.debug(f"用户 {data.sender_id} 删除记忆 {removed} 条：{unwanted}")
                msg.append(
                    f"已忘记 {removed} 条"
                    if removed
                    else f"没有找到包含「{unwanted}」的记忆"
                )
        save_user_info(data.sender_id, user_info)
        return msg


class SelfMemoryFunctionCalling(FunctionCalling):
    function_name = "self_note"
    aliases = ("self_memory",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = True
    description = (
        "记下你自己（亚托莉）的经历与感受，不是关于用户的资料。"
        f"上限 {SELF_MEMORY_LIMIT} 条，超出先入先出。"
        "用于保持你作为独立个体的连续性：今天发生了什么、你对谁有什么感觉、"
        "你答应了什么。只在确有值得留下的经历时调用，日常寒暄不要记。"
    )
    args: ClassVar = [
        FunctionCallingArg(
            name="mem",
            _type="str",
            description=(
                "你自己的经历或感受，用第一人称简短短语，"
                "如「今天被说成机器人，有点不服气」。不要写时间戳"
            ),
        ),
        FunctionCallingArg(
            name="emotion",
            _type="float",
            description=(
                "这件事对你的情绪冲击，-1.0 到 1.0。委屈/难过取负，"
                "开心/被感动取正。越强的事你记得越久，可选"
            ),
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        mem = data.data.get("mem")
        if not mem:
            return "没有内容，未记录"
        try:
            value = float(data.data.get("emotion") or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        ok = add_self_memory(str(mem), emotion=value)
        if not ok:
            return "记录失败"
        log.debug(f"亚托莉自我记忆：{mem} (情绪 {value:+.2f})")
        return f"已记下（共上限 {SELF_MEMORY_LIMIT} 条）"


class GetMemoriesFunctionCalling(FunctionCalling):
    function_name = "recall"
    aliases = ("get_memories",)
    scope = FunctionScope.CHAT
    description = "根据语义检索长期记忆。仅在需要回忆相关历史事实时使用，由你自行决定查询数量和最低相似度。"
    args: ClassVar = [
        FunctionCallingArg(name="query", _type="str", description="要回忆的主题或事实"),
        FunctionCallingArg(
            name="top_k",
            _type="int",
            description="返回记忆数量，建议 1 到 5，由你根据需要决定",
        ),
        FunctionCallingArg(
            name="min_similarity",
            _type="float",
            description="最低相似度，范围 0 到 1，由你根据需要决定",
        ),
    ]

    can_enable = staticmethod(_embedding_optional)

    @staticmethod
    async def call(data: FunctionCallingData):
        query = data.data.get("query", "")
        top_k = data.data.get("top_k", 5)
        min_similarity = data.data.get("min_similarity")
        if not query:
            return []
        return await memory_manager.get_memories(
            query,
            int(top_k),
            min_similarity,
            chat_id=data.chat_id,
            subject=data.sender_id,
        )


class AccessMemoryFunctionCalling(FunctionCalling):
    function_name = "reinforce"
    aliases = ("access_memory",)
    scope = FunctionScope.CHAT
    side_effect = True
    description = "采用并强化一条已经检索到的长期记忆。只能采用检索结果中的记忆，并自行决定强化值。"
    args: ClassVar = [
        FunctionCallingArg(
            name="memory_id", _type="int", description="检索结果中的记忆 ID"
        ),
        FunctionCallingArg(
            name="reinforce",
            _type="float",
            description="重要度强化值，建议 0 到 0.2，由你根据本次使用价值决定",
        ),
    ]

    can_enable = staticmethod(_embedding_optional)

    @staticmethod
    async def call(data: FunctionCallingData):
        memory_id = data.data.get("memory_id")
        reinforce = data.data.get("reinforce", 0.1)
        if memory_id is None:
            return "请提供要采用的记忆 ID"
        row = await memory_manager.access_memory(
            {"id": int(memory_id)},
            float(reinforce),
            chat_id=data.chat_id,
            subject=data.sender_id,
        )
        if row is None:
            return "这条记忆不属于当前会话，不能采用"
        return row
