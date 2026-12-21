from typing import ClassVar

from pydantic import BaseModel

from ATRI.exceptions import str_traceback

from ..config import config
from ..event import AgentEventBus
from ..utils import log
from .function_permission import (
    FunctionScope,
    PermissionContext,
    PermissionResolver,
)
from .history import History
from .sender import ChatSender


class FunctionCallingArg:
    def __init__(self, name: str, _type: str, description: str):
        self.name = name
        self.type = _type
        self.description = description


def _context_for(user_id: str = "", chat_id: str = "", bot=None) -> PermissionContext:
    """没有显式权限上下文时的兜底。

    有真实用户 ID 就按该用户求值（旧调用只传 sender / user_id）；
    完全没有对话人（后台、测试、主动开口）时按 ``system`` 处理——
    保持旧行为，而不是把所有无参调用都判成 ``user`` 后大面积不可用。
    """
    uid = str(user_id or "").strip()
    if not uid:
        return PermissionContext.system(
            chat_id=str(chat_id or ""),
            bot_id=str(getattr(bot, "self_id", "") or "") if bot is not None else "",
        )
    return PermissionContext(
        user_id=uid,
        chat_id=str(chat_id or ""),
        bot_id=str(getattr(bot, "self_id", "") or "") if bot is not None else "",
        level=PermissionResolver.resolve_level(uid),
    )


class FunctionCallingData:
    def __init__(
        self,
        sender_id: str,
        chat_id: str,
        sender: ChatSender,
        data: dict,
        current_history: History | None = None,
        bot=None,
        permission: PermissionContext | None = None,
        reply_to_message_id: str = "",
    ):
        self.sender_id = sender_id
        self.chat_id = chat_id
        self.sender = sender
        self.data = data
        self.current_history = current_history
        self._bot = bot
        self.permission = permission or _context_for(sender_id, chat_id, bot)
        #: S9：本条消息的 id；开启引用回复时第一条输出会带上它。
        self.reply_to_message_id = str(reply_to_message_id or "")

    @property
    def bot(self):
        """当前这次对话用的 bot。

        **必须显式传进来**：`data` 只是本次调用的参数 (`dict`)，里面没有
        bot。之前误以为它是 `ChatArgs`、用 `getattr(self.data, "bot")` 去取，
        结果永远是 `None`，定时任务存下来的 `bot_id` 一直是空串——到点只能
        随便挑一个 bot 发，发到不相关的群上就是「群不存在」。

        定时任务必须记住**创建它的那个 bot**：多实例部署下，
        到点换另一个身份发言是错的。
        """
        return self._bot if self._bot is not None else getattr(self.data, "bot", None)

    @property
    def bot_id(self) -> str:
        """bot 的标识，用于存进定时任务并精确匹配。"""
        bot = self.bot
        return str(getattr(bot, "self_id", "") or "") if bot is not None else ""

    @property
    def mtype(self) -> int:
        """对话通道的协议类型：0 = OneBot，1 = QQ 官方。"""
        return int(getattr(self.sender, "mtype", 0) or 0)

    @property
    def mention_target(self) -> str:
        """要 @ 的人。"""
        return str(self.sender_id or "").strip()


class EnableCheck(BaseModel):
    """技能/功能的环境可用性判定结果"""

    available: bool = True
    reason: str = ""
    """不可用原因，供 UI 灰显 tooltip 与排障使用"""


class FunctionCalling:
    function_name = ""
    aliases: ClassVar[tuple[str, ...]] = ()
    """旧名 / 别名。解析时归一到 ``function_name``，提示词与回填只用新名。"""
    description = ""
    args: ClassVar[list[FunctionCallingArg]] = []
    essential: ClassVar[bool] = False
    """核心功能：始终启用，不受手动开关影响（见 FunctionCallingManager）"""
    prompt_hidden: ClassVar[bool] = False
    """不进入常规功能提示词，但仍可被模型直接调用。

    与插件 `rare_functions` 的区别：rare 只能经 `call` 调用（受 bot 权限约束），
    `prompt_hidden` 只是不给提示词占位，例如仅在技能索引被截断时才提示的
    `skills()`。
    """
    scope: ClassVar[FunctionScope] = FunctionScope.BOT
    """默认作用域。忘记声明时按 ``bot`` 处理——最安全，普通用户不会误用。"""
    scope_by_action: ClassVar[dict[str, FunctionScope]] = {}
    """按动作细分作用域，例如读本群 ``chat``、写本群 ``group``。"""
    returns_data: ClassVar[bool] = True
    """调用结果是否需要回填给思考。

    ``False`` 表示副作用调用（发消息 / 发表情 / 改状态），派发后立即返回，
    结果不进入下一轮上下文。默认 ``True``：忘记声明时行为退化为「安全但慢」，
    而不是把真实结果悄悄丢掉。
    """
    side_effect: ClassVar[bool] = False
    """调用是否会修改状态或产生外部副作用。

    ``returns_data=False`` 的工具自动视为副作用；``returns_data=True`` 但会
    改状态的工具（如 ``plan`` / ``wear`` / ``home`` / ``go``）必须显式声明
    本字段，才能被 ``max_side_effects_per_turn`` 计数与拦截。
    """
    parallel_safe: ClassVar[bool] = True
    """同一轮里能否与其他数据调用并发执行。

    发送类必须是 ``False``（保持模型输出顺序）；会改共享状态或调用模型的
    生活系统写操作也应为 ``False``，由执行器放进串行 lane。
    """

    @classmethod
    def can_enable(cls) -> EnableCheck:
        """① 当前环境能否开启该功能（与对话人无关）。"""
        return EnableCheck()

    @classmethod
    def is_available_for(cls, sender: ChatSender | None, user_id: str) -> bool:
        """② 对当前对话人是否可用。sender 可能为 None（后台/测试调用），必须容忍。"""
        return True

    @classmethod
    def action_for(cls, data: FunctionCallingData) -> str:
        """③ 本次调用的动作名，用于 ``scope_by_action``。默认无动作。"""
        return ""

    @staticmethod
    async def call(data: FunctionCallingData):
        pass


class FunctionCallingUnavailableError(Exception):
    """FC 存在但当前不可用（手动关闭 / 环境不支持 / 当前对话人不可用）"""


class FunctionCallingEssentialError(Exception):
    """核心功能不可关闭（say 等）"""


def _plugin_enabled(function_name: str) -> bool:
    """功能所属插件的整体开关；不属于任何插件时恒为 True。"""
    from .function_plugin.manage import function_plugin_manager

    return function_plugin_manager.is_enabled(
        function_plugin_manager.owner_of_function(function_name)
    )


def _plugin_rare(function_name: str) -> bool:
    """该功能是否被功能插件声明为不常用（只能经 call 调用）。"""
    from .function_plugin.manage import function_plugin_manager

    return function_plugin_manager.is_rare_function(function_name)


class FunctionCallingManager:
    function_calling: ClassVar[dict[str, type[FunctionCalling]]] = {}
    alias_index: ClassVar[dict[str, str]] = {}
    """旧名 / 别名 → 规范名。注册时建立，解析后统一用规范名。"""
    _alias_warned: ClassVar[set[str]] = set()

    @classmethod
    def _name_conflicts(
        cls,
        func: type[FunctionCalling],
        *,
        replacing: str = "",
    ) -> list[str]:
        """列出与已注册工具冲突的名字；允许替换自身规范名时跳过它。"""
        name = str(func.function_name or "").strip()
        if not name:
            raise ValueError("功能缺少 function_name")
        aliases = {
            str(alias).strip()
            for alias in (getattr(func, "aliases", ()) or ())
            if str(alias).strip() and str(alias).strip() != name
        }
        conflicts: list[str] = []
        if name != replacing and name in cls.function_calling:
            conflicts.append(f"功能名 {name}")
        name_target = cls.alias_index.get(name)
        if name_target and name_target != replacing and name_target != name:
            conflicts.append(f"别名 {name}（属于 {name_target}）")
        for alias in sorted(aliases):
            if alias != replacing and alias in cls.function_calling:
                conflicts.append(f"功能名 {alias}")
            target = cls.alias_index.get(alias)
            if target and target != name and target != replacing:
                conflicts.append(f"别名 {alias}（属于 {target}）")
        return conflicts

    @classmethod
    def snapshot(cls, name: str) -> dict:
        """保存某个功能的当前定义与别名，供注册失败时恢复。"""
        canonical = cls.resolve_name(name)
        return {
            "name": canonical,
            "func": cls.function_calling.get(canonical),
            "aliases": {
                alias: target
                for alias, target in cls.alias_index.items()
                if target == canonical
            },
        }

    @classmethod
    def restore(cls, snapshot: dict):
        """恢复到 ``snapshot`` 记录的定义；不存在时保持未注册。"""
        canonical = str(snapshot.get("name") or "")
        if not canonical:
            return
        cls.function_calling.pop(canonical, None)
        for alias, target in list(cls.alias_index.items()):
            if target == canonical:
                cls.alias_index.pop(alias, None)
        func = snapshot.get("func")
        if func is not None:
            cls.function_calling[canonical] = func
        for alias, target in (snapshot.get("aliases") or {}).items():
            cls.alias_index[alias] = target

    @classmethod
    def register(cls, func: type[FunctionCalling], *, replace: bool = False):
        name = str(func.function_name or "").strip()
        existing = cls.function_calling.get(name)
        conflicts = cls._name_conflicts(
            func, replacing=name if replace and existing is not None else ""
        )
        if conflicts:
            raise ValueError(
                f"功能 {name or '?'} 与已注册工具冲突：{'、'.join(conflicts)}"
            )
        snapshot = cls.snapshot(name) if existing is not None else None
        try:
            cls.function_calling[name] = func
            aliases = {
                str(alias).strip()
                for alias in (getattr(func, "aliases", ()) or ())
                if str(alias).strip()
            }
            # 同名类重新注册时，清掉已经不再声明的旧别名，避免指向过期实现。
            for alias, canonical in list(cls.alias_index.items()):
                if canonical == name and alias not in aliases:
                    cls.alias_index.pop(alias, None)
            for alias in aliases:
                if alias != name:
                    cls.alias_index[alias] = name
            if getattr(func, "essential", False):
                cls.purge_essential_disables()
        except Exception:
            if snapshot is not None:
                cls.restore(snapshot)
            else:
                cls.unregister(name)
            raise

    @classmethod
    def clear_all(cls):
        cls.function_calling.clear()
        cls.alias_index.clear()
        cls._alias_warned.clear()

    @classmethod
    def unregister(cls, name: str) -> type[FunctionCalling] | None:
        """摘除一个功能及其全部别名；插件回滚 / 卸载时使用。"""
        canonical = cls.resolve_name(name)
        func = cls.function_calling.pop(canonical, None)
        for alias, target in list(cls.alias_index.items()):
            if target == canonical:
                cls.alias_index.pop(alias, None)
        return func

    @classmethod
    def resolve_name(cls, name: str) -> str:
        """把旧名 / 别名解析成规范名；未注册的名字原样返回。"""
        key = str(name or "").strip()
        if key in cls.function_calling:
            return key
        canonical = cls.alias_index.get(key)
        if canonical and canonical in cls.function_calling:
            if key not in cls._alias_warned:
                cls._alias_warned.add(key)
                log.debug(f"功能调用名 {key} 是旧名，已归一为 {canonical}")
            return canonical
        return key

    @classmethod
    def _disabled_set(cls) -> set[str]:
        return {
            cls.resolve_name(name)
            for name in (config.get("function_calling_disable") or [])
        }

    # ---- 手动开关（存 AgentConfig 的禁用列表：默认启用，列表只记例外）----

    @classmethod
    def is_essential(cls, name: str) -> bool:
        """核心功能：维持对话闭环所必需，永远启用，不能被手动关闭。"""
        func = cls.function_calling.get(cls.resolve_name(name))
        return bool(getattr(func, "essential", False))

    @classmethod
    def is_rare(cls, name: str) -> bool:
        """不常用功能：不进入常规功能提示词，只能由 call 调用。"""
        return _plugin_rare(cls.resolve_name(name))

    @classmethod
    def is_manually_enabled(cls, name: str) -> bool:
        canonical = cls.resolve_name(name)
        if cls.is_essential(canonical):
            return True
        return canonical not in cls._disabled_set()

    @classmethod
    def is_plugin_enabled(cls, name: str) -> bool:
        return _plugin_enabled(cls.resolve_name(name))

    @classmethod
    def owner_of(cls, name: str) -> str:
        """功能所属插件名；不属于任何插件时为空串。"""
        from .function_plugin.manage import function_plugin_manager

        return function_plugin_manager.owner_of_function(cls.resolve_name(name)) or ""

    @classmethod
    def set_manually_enabled(cls, name: str, enabled: bool):
        canonical = cls.resolve_name(name)
        if not enabled and cls.is_essential(canonical):
            raise FunctionCallingEssentialError(
                f"功能 {canonical} 是核心功能，不能关闭"
            )
        # config.get() 返回内部引用，必须构造新列表后 config.set 才会落盘
        names = list(config.get("function_calling_disable") or [])
        # 旧名与规范名视为同一个开关，避免迁移期出现「关了一个另一个还开着」。
        names = [item for item in names if cls.resolve_name(item) != canonical]
        if not enabled:
            names.append(canonical)
        config.set("function_calling_disable", names)

    @classmethod
    def purge_essential_disables(cls) -> list[str]:
        """把核心功能名从禁用列表中剔除（手动改配置 / 旧版本残留都会在这里被纠正）。

        返回被修复后的列表；没有变化时不写盘。
        """
        names = list(config.get("function_calling_disable") or [])
        kept: list[str] = []
        for name in names:
            canonical = cls.resolve_name(name)
            if cls.is_essential(canonical) or canonical in kept:
                continue
            kept.append(canonical)
        if kept != names:
            config.set("function_calling_disable", kept)
        return kept

    # ---- 可用性（手动开关 ∧ 环境 ∧ 对话人）----

    @classmethod
    def get_can_enable(cls, name: str) -> EnableCheck:
        canonical = cls.resolve_name(name)
        func = cls.function_calling.get(canonical)
        if func is None:
            return EnableCheck(available=False, reason="功能未注册")
        try:
            return func.can_enable()
        except Exception as e:
            log.warning(f"功能 {canonical} 环境可用性检查失败:{str_traceback(e)}")
            return EnableCheck(available=False, reason="环境可用性检查失败")

    @classmethod
    def _context(
        cls,
        sender: ChatSender | None = None,
        user_id: str = "",
        permission: PermissionContext | None = None,
    ) -> PermissionContext:
        if permission is not None:
            return permission
        return _context_for(user_id)

    @classmethod
    def availability(
        cls,
        name: str,
        sender: ChatSender | None = None,
        user_id: str = "",
        permission: PermissionContext | None = None,
        action: str | None = None,
        *,
        record: bool = True,
    ) -> EnableCheck:
        """功能是否可用，并给出**具体原因**。

        判定顺序：注册 → 权限（含全局/插件开关、能力上限、个人与等级规则）
        → 环境 → 对话人。

        :param record: 是否写拒绝埋点。列清单（``get_available``）只是求值，
            不是「模型试图越权」，必须传 ``False``——否则每处理一条消息都会
            为每个 bot 作用域功能各写一条 ``permission_denied``，把真实拒绝淹掉。
        """
        canonical = cls.resolve_name(name)
        func = cls.function_calling.get(canonical)
        if func is None:
            return EnableCheck(available=False, reason="功能未注册")

        ctx = cls._context(sender, user_id, permission)
        decision = PermissionResolver.check(canonical, ctx, action, record=record)
        if not decision.allowed:
            return EnableCheck(available=False, reason=decision.reason)

        check = cls.get_can_enable(canonical)
        if not check.available:
            return check
        try:
            if not bool(func.is_available_for(sender, user_id)):
                return EnableCheck(available=False, reason="当前对话人不可用")
        except Exception as e:
            log.warning(f"功能 {canonical} 对话人可用性检查失败:{str_traceback(e)}")
            return EnableCheck(available=False, reason="对话人可用性检查失败")
        return EnableCheck()

    @classmethod
    def is_available(
        cls,
        name: str,
        sender: ChatSender | None = None,
        user_id: str = "",
        permission: PermissionContext | None = None,
        action: str | None = None,
        *,
        record: bool = True,
    ) -> bool:
        return cls.availability(
            name, sender, user_id, permission, action, record=record
        ).available

    @classmethod
    def get_available(
        cls,
        sender: ChatSender | None = None,
        user_id: str = "",
        permission: PermissionContext | None = None,
    ) -> dict[str, type[FunctionCalling]]:
        """保持注册顺序（= 提示词顺序）的可用功能子集。

        **求值不写拒绝埋点**：这里只是在拼提示词，模型并没有试图调用这些
        功能。写埋点会让每条消息都产出 4~6 条 ``permission_denied``，
        真正的越权尝试反而查不出来。
        """
        return {
            name: func
            for name, func in cls.function_calling.items()
            if not _plugin_rare(name)
            and not bool(getattr(func, "prompt_hidden", False))
            and cls.availability(
                name, sender, user_id, permission, record=False
            ).available
        }

    @classmethod
    def get_rare_available(
        cls,
        sender: ChatSender | None = None,
        user_id: str = "",
        permission: PermissionContext | None = None,
    ) -> dict[str, type[FunctionCalling]]:
        """可由 call 调用的不常用功能子集（不进常规提示词）。求值同样不写埋点。"""
        return {
            name: func
            for name, func in cls.function_calling.items()
            if name != "call"
            and _plugin_rare(name)
            and cls.availability(
                name, sender, user_id, permission, record=False
            ).available
        }

    @classmethod
    def hidden_available(
        cls,
        sender: ChatSender | None = None,
        user_id: str = "",
        permission: PermissionContext | None = None,
    ) -> dict[str, type[FunctionCalling]]:
        """``prompt_hidden`` 但仍可直接调用、且当前可用的功能。

        它们不进常规清单，但提示词里点名要求使用（例如 ``say_exact``），
        需要单独列出来，否则会和「禁止调用未列出的功能」自相矛盾。
        """
        return {
            name: func
            for name, func in cls.function_calling.items()
            if bool(getattr(func, "prompt_hidden", False))
            and cls.availability(
                name, sender, user_id, permission, record=False
            ).available
        }

    @classmethod
    def action_for(cls, name: str, data: FunctionCallingData) -> str:
        canonical = cls.resolve_name(name)
        func = cls.function_calling.get(canonical)
        if func is None:
            return ""
        try:
            return str(func.action_for(data) or "")
        except Exception as exc:
            log.debug(f"功能 {canonical} 动作解析失败，按默认作用域处理：{exc}")
            return ""

    @classmethod
    async def call(cls, func_name: str, data: FunctionCallingData):
        canonical = cls.resolve_name(func_name)
        if canonical not in cls.function_calling:
            raise KeyError(func_name)
        action = cls.action_for(canonical, data)
        decision = PermissionResolver.check(canonical, data.permission, action)
        if not decision.allowed:
            raise FunctionCallingUnavailableError(
                f"功能 {canonical} 当前不可用：{decision.reason}"
            )
        if not cls.is_available(
            canonical,
            data.sender,
            data.sender_id,
            data.permission,
            action,
            record=False,
        ):
            check = cls.availability(
                canonical,
                data.sender,
                data.sender_id,
                data.permission,
                action,
                record=False,
            )
            raise FunctionCallingUnavailableError(
                f"功能 {canonical} 当前不可用：{check.reason or '未知原因'}"
            )
        return await cls.function_calling[canonical].call(data)


def register_function_calling():
    """按 ``functions`` 里的顺序注册全部功能；顺序决定提示词与 UI 的顺序。"""
    FunctionCallingManager.clear_all()
    from .functions import FUNCTION_CALLINGS

    for calling in FUNCTION_CALLINGS:
        FunctionCallingManager.register(calling)

    from .function_plugin.builtin import register_builtin_function_plugins

    register_builtin_function_plugins()
    _log_function_plugin_problems()
    AgentEventBus.publish_sync(event_type="register_FC", source="agent")


def _log_function_plugin_problems():
    """校验功能插件声明的成员是否真的存在（只记日志，不阻断加载）。"""
    from .function_plugin.manage import function_plugin_manager
    from .skills import skill_manager

    try:
        function_plugin_manager.log_member_problems(
            set(FunctionCallingManager.function_calling),
            {skill.name for skill in skill_manager.list_all()},
        )
    except Exception as e:
        log.warning(f"功能插件成员校验失败:{str_traceback(e)}")
