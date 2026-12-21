"""关系与用户：好感、关系设定、情绪、资料与别名。"""

from typing import ClassVar

from ...llm import llm_manager
from ...utils import log
from ..function_calling import (
    EnableCheck,
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
)
from ..function_permission import FunctionScope
from ..function_shared import _as_bool, _resolve_account
from ..state import feel
from ..telemetry import telemetry
from ..user import get_user_info, save_user_info
from ..user_profile import UserProfile

#: 好感度范围；写侧自己夹住，签到抽卡按 love/100 算概率，越界会让下游恒真。
LOVE_MIN = -1000
LOVE_MAX = 1000


class LoveChangeFunctionCalling(FunctionCalling):
    function_name = "love"
    aliases = ("love_change",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = True
    description = (
        "更改你对用户的好感度（长期关系评价）。"
        "注意：好感度不会改变你当下的心情——心情用 feel 记录。"
    )
    args: ClassVar = [
        FunctionCallingArg(
            name="num", _type="int", description="与对话人好感度增减数值"
        )
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        # 处理好感度变化
        num = data.data.get("num", 0)
        if num:
            user_info = get_user_info(data.sender_id)
            before = int(user_info.love or 0)
            user_info.love = max(LOVE_MIN, min(LOVE_MAX, before + int(num)))
            save_user_info(data.sender_id, user_info)
            return f"用户 {data.sender_id} 好感度变化：{num}, 当前值：{user_info.love}"


class RelationSetFunctionCalling(FunctionCalling):
    function_name = "rel_set"
    aliases = ("relation_set",)
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = True
    description = (
        "设置你对某个人的关系态度（不是心情，也不是好感度）。"
        "用于记录「刚吵完架」「在闹别扭」「最近很黏人」这类针对某个人的状态。"
        "与 feel 的区别：feel 是你此刻的情绪（会自然消退、对所有人一样），"
        "这个只对当前对话人生效，且不会自动消退——和好需要你主动清空。"
    )
    args: ClassVar = [
        FunctionCallingArg(
            name="tag",
            _type="str",
            description=(
                "态度标签，简短短语，如「在闹别扭」「刚吵完架」「最近很黏人」。"
                "传空字符串表示清除当前态度（和好、恢复正常）"
            ),
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        tag = str(data.data.get("tag") or "").strip()
        if len(tag) > 20:
            return "标签太长（最多 20 字），请用简短短语"
        user_info = get_user_info(data.sender_id)
        user_info.mood_tag = tag
        save_user_info(data.sender_id, user_info)
        if tag:
            return f"已记下你对这个人的态度：{tag}"
        return "已清除对这个人的态度，恢复正常"


class FeelFunctionCalling(FunctionCalling):
    function_name = "feel"
    scope = FunctionScope.CHAT
    returns_data = False
    parallel_safe = True
    description = (
        "表达你此刻的情绪，会持续影响接下来一段时间的语气。"
        "如被冒犯、被感动、被逗笑、觉得无聊。"
    )
    args: ClassVar = [
        FunctionCallingArg(
            name="mood",
            _type="float",
            description="心情变化，-1.0 到 1.0，负数变差、正数变好；不需要就省略",
        ),
        FunctionCallingArg(
            name="irritation",
            _type="float",
            description="烦躁增加量，0.0 到 1.0；被冒犯/被反复打扰时用，不需要就省略",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        mood = data.data.get("mood")
        irritation = data.data.get("irritation")
        if mood is None and irritation is None:
            return "没有变化"
        try:
            state = feel(
                mood=float(mood or 0.0),
                irritation=float(irritation or 0.0),
            )
        except (TypeError, ValueError):
            return "情绪参数无效"
        log.debug(f"情绪变化 mood={state.mood:.2f} irritation={state.irritation:.2f}")
        telemetry.feel(mood=state.mood, irritation=state.irritation, source="feel_tool")
        return f"你现在的感受：{state.describe() or '很平静'}"


class RelationQueryFunctionCalling(FunctionCalling):
    function_name = "rel_get"
    aliases = ("relation_query",)
    scope = FunctionScope.CHAT
    description = (
        "查询你与某个人的关系，或列出你认识的人。\n"
        "提示词里只会给出当前对话人的关系，其他人都要在这里查。\n"
        "查不到就如实说不太记得，不要凭印象编一个关系出来。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="name",
            _type="str",
            description="（可选）要查的人：QQ 号、名字或别名",
        ),
        FunctionCallingArg(
            name="master",
            _type="bool",
            description="（可选）查主人信息时置为 true",
        ),
        FunctionCallingArg(
            name="list_all",
            _type="bool",
            description="（可选）列名单时置为 true，按熟络度最多 10 位",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..user import describe_masters, find_user, list_known_users

        keyword = str(data.data.get("name") or "").strip()
        wants_master = _as_bool(data.data.get("master"))
        wants_all = _as_bool(data.data.get("list_all"))
        if not (keyword or wants_master or wants_all):
            return (
                "给一个参数：name 查某个人，master=true 查主人，"
                "list_all=true 列名单（按熟络度最多 10 位）。"
            )

        # 给几个参数就返回几份结果，不要求「三选一」：一次问「我和主人熟吗，
        # 顺带列下我认识谁」本来就是两个问题，没必要逼它分两次调用。
        blocks = []
        if keyword:
            found = find_user(keyword)
            if found is None:
                blocks.append(
                    f"你不太记得「{keyword}」这个人。可以如实说不认识，不要编。"
                )
            else:
                here = (
                    "（就是正在跟你说话的这位）"
                    if found["user_id"] == str(data.sender_id)
                    else ""
                )
                text = f"{found['user_id']}{here}：{found['relation']}"
                if found["profile"]:
                    text += f"\n你对他的印象：{found['profile']}"
                blocks.append(text)

        if wants_master:
            blocks.append(describe_masters())

        if wants_all:
            users = list_known_users()
            if not users:
                blocks.append("你还没记住任何人。")
            else:
                lines = ["你认识的人（按熟悉程度）："]
                for u in users:
                    label = u["user_id"]
                    if u["nickname"]:
                        label += f"（{u['nickname']}）"
                    if u["alias"]:
                        label += "别名：" + "、".join(u["alias"])
                    if u["user_id"] == str(data.sender_id):
                        label += "（就是正在跟你说话的这位）"
                    lines.append(f"- {label}：{u['relation']}")
                blocks.append("\n".join(lines))

        return "\n\n".join(blocks)


class GetUserInfoFunctionCalling(FunctionCalling):
    function_name = "user"
    aliases = ("get_user_info",)
    scope = FunctionScope.CHAT
    description = (
        "查一个人的完整资料：QQ 号、昵称、别名、关系、好感度、熟络度、你对他的印象。\n"
        "查询串可以是 **QQ 号、名字或别名**，三者都认；"
        "查不到就如实说不记得，不要编。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="query",
            _type="str",
            description="QQ 号 / 名字 / 别名任选其一",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..user import find_user

        keyword = str(data.data.get("query") or "").strip()
        if not keyword:
            return "要给个 QQ 号、名字或别名才能查。"

        found = find_user(keyword)
        if found is None:
            return f"你不太记得「{keyword}」这个人。可以如实说不认识，不要编。"

        lines = [f"QQ {found['user_id']}"]
        if found["nickname"]:
            lines[0] += f"（{found['nickname']}）"
        if found["is_master"]:
            lines[0] += "——这是你主人"
        if found["alias"]:
            lines.append("别名：" + "、".join(found["alias"]))
        lines.append(f"关系：{found['relation']}")
        lines.append(f"好感度 {found['love']}，熟络度 {found['familiarity']:.2f}")
        if found["profile"]:
            lines.append(f"你对他的印象：{found['profile']}")
        return "\n".join(lines)


class UserAliasFunctionCalling(FunctionCalling):
    function_name = "alias"
    aliases = ("user_alias",)
    scope = FunctionScope.CHAT
    # 整行读改写 USERDATA，并发会互相覆盖。
    side_effect = True
    parallel_safe = False
    description = (
        "记下或忘掉一个人的别名（外号、习惯称呼）。\n"
        "什么时候用：有人说「叫我小 A」「他外号是 A 酱」，"
        "或者你发现大家老用另一个名字称呼某人时。\n"
        "先用 user 确认是哪个人，再记下来；记错了用 opt=remove 去掉。"
    )
    args: ClassVar[list[FunctionCallingArg]] = [
        FunctionCallingArg(
            name="query",
            _type="str",
            description="QQ 号 / 名字 / 已有别名，用来定位是哪个人",
        ),
        FunctionCallingArg(
            name="alias",
            _type="str",
            description="要记下或去掉的别名（不超过 20 字）",
        ),
        FunctionCallingArg(
            name="opt",
            _type="str",
            description="'add' 记下（默认），'remove' 去掉",
        ),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ..user import add_alias, find_user, remove_alias

        query = str(data.data.get("query") or "").strip()
        alias = str(data.data.get("alias") or "").strip()
        opt = str(data.data.get("opt") or "add").strip().lower()
        if not alias:
            return "要说明记哪个别名。"

        found = find_user(query)
        if found is None and query.isdigit():
            # 还没聊过的人也该能记别名：直接用 QQ 号定位，不要求先有档案。
            target = query
        elif found is None:
            return f"你不太记得「{query}」这个人，先确认是哪位再说。"
        else:
            target = found["user_id"]

        if opt == "remove":
            ok, message = remove_alias(target, alias)
        else:
            ok, message = add_alias(target, alias)
        return f"（{target}）{message}" if ok else message


class UserProfileGetFunctionCalling(FunctionCalling):
    function_name = "profile"
    aliases = ("user_profile",)
    scope = FunctionScope.CHAT
    # 整行读改写 USERDATA，且会调模型，并发会互相覆盖。
    side_effect = True
    parallel_safe = False
    description = "获取或修改指定用户的用户画像。用户画像是用于存储用户的个性化信息和偏好设置的文本数据，它可以包含用户的兴趣、行为模式、偏好设置等信息，用于在与用户交互时提供更个性化的体验。同时也可以用于存储你对用户的看法和评价，可以多次调用"
    args: ClassVar = [
        FunctionCallingArg(
            name="opt",
            _type="str",
            description="操作类型，'get'表示获取，'change'表示修改",
        ),
        FunctionCallingArg(name="user_id", _type="str", description="目标用户ID"),
        FunctionCallingArg(
            name="profile_change",
            _type="str",
            description="如何更改用户画像，仅能改你自己（对话人）的画像，仅在change操作时需要",
        ),
    ]

    @classmethod
    def can_enable(cls) -> EnableCheck:
        if not llm_manager.has_slot("profile"):
            return EnableCheck(available=False, reason="未配置画像模型")
        return EnableCheck()

    @staticmethod
    async def call(data: FunctionCallingData):
        user_id = str(data.data.get("user_id") or "").strip()
        opt = data.data.get("opt")
        profile_change = data.data.get("profile_change")
        if opt == "get":
            return UserProfile.get_profile(user_id)
        elif opt == "change":
            # 只允许改对话人自己的画像：这个字段每轮都进提示词，
            # 放开等于谁都能改写她对第三人的判断。
            if not user_id or _resolve_account(user_id) != _resolve_account(
                data.sender_id
            ):
                return "只能修改你自己（当前对话人）的用户画像"
            log.info(f"用户 {user_id} 更改画像：{profile_change}")
            now_user_profile = await UserProfile.change_profile(user_id, profile_change)
            return f"用户 {user_id} 画像更改成功: {now_user_profile}"
