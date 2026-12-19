from dataclasses import dataclass
from enum import Enum

from ATRI.bot.status import BotStatus, GlobalStatus
from ATRI.service import ServiceConfig, ServiceTools

from . import limit
from . import settings as auth_settings
from .reason import BlockReason
from .snapshot import AuthSnapshot


class Decision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"


@dataclass(frozen=True)
class PolicyResult:
    decision: Decision
    reason: BlockReason | None = None
    stage: str = ""
    detail: str = ""

    @property
    def denied(self) -> bool:
        return self.decision is Decision.DENY


ALLOW = PolicyResult(Decision.ALLOW)


def check_global(snapshot: AuthSnapshot) -> PolicyResult:
    reason = GlobalStatus.check_blocked(
        snapshot.user_id or None, snapshot.group_id or None
    )
    if reason is None:
        return ALLOW
    return PolicyResult(Decision.DENY, reason, "global", snapshot.describe())


def check_bot(snapshot: AuthSnapshot) -> PolicyResult:
    reason = BotStatus.check_blocked(
        snapshot.bot_id, snapshot.user_id or None, snapshot.group_id or None
    )
    if reason is None:
        return ALLOW
    return PolicyResult(Decision.DENY, reason, "bot", snapshot.describe())


def check_service(snapshot: AuthSnapshot) -> PolicyResult:
    service = snapshot.service
    if not service or service not in ServiceTools.service_list:
        return ALLOW
    reason = ServiceTools(service).check_service(
        snapshot.user_id or None, snapshot.group_id or None
    )
    if reason is None:
        return ALLOW
    return PolicyResult(Decision.DENY, reason, "service", snapshot.describe())


def _targets(snapshot: AuthSnapshot, scope: str) -> list[tuple[str, str]]:
    """按作用范围展开成 ``(scope, target)`` 列表。"""
    pairs = (("user", snapshot.user_id), ("group", snapshot.group_id))
    if scope == "user":
        pairs = (("user", snapshot.user_id),)
    elif scope == "group":
        pairs = (("group", snapshot.group_id),)
    return [(name, target) for name, target in pairs if target]


def _runtime_reason(
    service: str, config: ServiceConfig, snapshot: AuthSnapshot, current: float
) -> BlockReason | None:
    targets = _targets(snapshot, config.limit_scope)
    if not targets:
        return None

    if config.cd > 0:
        for scope, target in targets:
            if not limit.cooldown.ready(
                service, scope, target, config.cd, current=current
            ):
                return BlockReason.SERVICE_CD

    if config.max_count > 0 and config.limit_window > 0:
        for scope, target in targets:
            if not limit.counter.can_hit(
                service,
                scope,
                target,
                config.limit_window,
                config.max_count,
                current=current,
            ):
                return BlockReason.SERVICE_LIMIT
    return None


def _consume(
    service: str, config: ServiceConfig, snapshot: AuthSnapshot, current: float
) -> None:
    for scope, target in _targets(snapshot, config.limit_scope):
        if config.cd > 0:
            limit.cooldown.touch(service, scope, target, current=current)
        if config.max_count > 0 and config.limit_window > 0:
            limit.counter.hit(service, scope, target, current=current)


_RATE_SERVICE = "message_rate"


def _rate_targets(snapshot: AuthSnapshot, scope: str) -> list[tuple[str, str]]:
    """消息限流的作用域：用户 / 群 / 全局。"""
    if scope == "user":
        return [("user", snapshot.user_id)] if snapshot.user_id else []
    if scope == "group":
        return [("group", snapshot.group_id)] if snapshot.group_id else []
    if scope == "global":
        return [("global", "all")]
    return []


def check_rate(
    snapshot: AuthSnapshot,
    settings: auth_settings.AuthSettings,
    *,
    consume: bool = True,
) -> PolicyResult:
    """消息级限流：滑动窗口内同一主体发得太快就丢弃后续事件。

    与服务的 ``cd/max_count`` 分开计数：服务限流管的是「这个功能」，
    这里管的是「这个人/这个群/整个机器人收消息的速度」。默认只按用户。
    """
    if not settings.rate_limit_enabled:
        return ALLOW
    window = max(0.0, float(settings.rate_limit_window))
    max_count = int(settings.rate_limit_max)
    if window <= 0 or max_count <= 0:
        return ALLOW
    targets = _rate_targets(snapshot, settings.rate_limit_scope)
    if not targets:
        return ALLOW
    current = limit.now()
    if consume:
        for scope, target in targets:
            if not limit.counter.can_hit(
                _RATE_SERVICE, scope, target, window, max_count, current=current
            ):
                return PolicyResult(
                    Decision.DENY,
                    BlockReason.MESSAGE_RATE,
                    "rate",
                    snapshot.describe(),
                )
        for scope, target in targets:
            limit.counter.hit(_RATE_SERVICE, scope, target, current=current)
    return ALLOW


def check_runtime(snapshot: AuthSnapshot, *, consume: bool = True) -> PolicyResult:
    """检查服务的冷却与计次限制；``consume=False`` 时直接放行。

    同一条事件命中同一服务的多个 matcher 时，只有第一次需要判定 / 计次。
    """
    service = snapshot.service
    if not consume or not service or service not in ServiceTools.service_list:
        return ALLOW
    config = ServiceTools(service).load_service_config()
    current = limit.now()
    reason = _runtime_reason(service, config, snapshot, current)
    if reason is not None:
        return PolicyResult(Decision.DENY, reason, "service", snapshot.describe())
    _consume(service, config, snapshot, current)
    return ALLOW


CHECKS = (check_global, check_bot, check_service)


def evaluate(
    snapshot: AuthSnapshot,
    *,
    consume: bool = True,
    rate_settings: auth_settings.AuthSettings | None = None,
    rate_consume: bool | None = None,
) -> PolicyResult:
    """按固定顺序判定，返回第一个拦截原因。

    ``rate_settings`` 由调用方显式传入——直接 ``evaluate`` 的旧调用点不读
    配置文件，也就不会因为限流默认开启而意外创建 ``auth.json``。
    """
    for check in CHECKS:
        result = check(snapshot)
        if result.denied:
            return result
    result = check_runtime(snapshot, consume=consume)
    if result.denied or rate_settings is None:
        return result
    return check_rate(
        snapshot,
        rate_settings,
        consume=consume if rate_consume is None else rate_consume,
    )
