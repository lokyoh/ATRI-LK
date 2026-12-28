from .compat import (
    COMPAT_MATRIX,
    FRAMEWORK_MATRIX,
    CompatRow,
    assert_compatible,
    check_compatibility,
)
from .defaults import (
    DEFAULT_INIT_KWARGS,
    configure_nonebot,
    ensure_nonebot_initialized,
)
from .events import (
    CommonFields,
    GroupMessageEventFields,
    PrivateMessageEventFields,
    escape_text,
    fake_event,
    group_message_event,
    private_message_event,
)

__version__ = "0.1.0"

__all__ = [
    "COMPAT_MATRIX",
    "DEFAULT_INIT_KWARGS",
    "FRAMEWORK_MATRIX",
    "CommonFields",
    "CompatRow",
    "GroupMessageEventFields",
    "PrivateMessageEventFields",
    "__version__",
    "assert_compatible",
    "check_compatibility",
    "configure_nonebot",
    "ensure_nonebot_initialized",
    "escape_text",
    "fake_event",
    "group_message_event",
    "private_message_event",
]
