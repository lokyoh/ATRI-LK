"""功能调用实现：按领域分组，``FUNCTION_CALLINGS`` 的顺序就是注册与提示词顺序。"""

from .chat import (
    CallFunctionCalling,
    ReadMdMessageFunctionCalling,
    SayExactFunctionCalling,
    SendFaceFunctionCalling,
    SendMdMessageFunctionCalling,
    SendMessageFunctionCalling,
    SkipFunctionCalling,
)
from .life import (
    GoFunctionCalling,
    HomeFunctionCalling,
    PlanFunctionCalling,
    WearFunctionCalling,
    WhereFunctionCalling,
)
from .memory import (
    AccessMemoryFunctionCalling,
    GetMemoriesFunctionCalling,
    MemoryChangeFunctionCalling,
    SearchFunctionCalling,
    SelfMemoryFunctionCalling,
)
from .relations import (
    FeelFunctionCalling,
    GetUserInfoFunctionCalling,
    LoveChangeFunctionCalling,
    RelationQueryFunctionCalling,
    RelationSetFunctionCalling,
    UserAliasFunctionCalling,
    UserProfileGetFunctionCalling,
)
from .services import (
    GetCommandInfoFunctionCalling,
    GetServiceInfoFunctionCalling,
    GetServiceListFunctionCalling,
)
from .skills import (
    GetSkillContentFunctionCalling,
    ListSkillsFunctionCalling,
)
from .tasks import (
    CancelTaskFunctionCalling,
    ListTasksFunctionCalling,
    ScheduleTaskFunctionCalling,
)

FUNCTION_CALLINGS = (
    SendMessageFunctionCalling,
    SayExactFunctionCalling,
    SkipFunctionCalling,
    CallFunctionCalling,
    SendMdMessageFunctionCalling,
    ReadMdMessageFunctionCalling,
    LoveChangeFunctionCalling,
    RelationSetFunctionCalling,
    FeelFunctionCalling,
    SendFaceFunctionCalling,
    RelationQueryFunctionCalling,
    GetUserInfoFunctionCalling,
    UserAliasFunctionCalling,
    UserProfileGetFunctionCalling,
    ScheduleTaskFunctionCalling,
    ListTasksFunctionCalling,
    CancelTaskFunctionCalling,
    GetServiceListFunctionCalling,
    GetServiceInfoFunctionCalling,
    GetCommandInfoFunctionCalling,
    SearchFunctionCalling,
    MemoryChangeFunctionCalling,
    SelfMemoryFunctionCalling,
    GetMemoriesFunctionCalling,
    AccessMemoryFunctionCalling,
    ListSkillsFunctionCalling,
    GetSkillContentFunctionCalling,
    PlanFunctionCalling,
    WearFunctionCalling,
    HomeFunctionCalling,
    WhereFunctionCalling,
    GoFunctionCalling,
)
