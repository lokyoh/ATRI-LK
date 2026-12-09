"""系统服务与命令：列服务、看服务、查命令。"""

from typing import ClassVar

from ..function_calling import (
    FunctionCalling,
    FunctionCallingArg,
    FunctionCallingData,
)
from ..function_permission import FunctionScope


class GetServiceListFunctionCalling(FunctionCalling):
    function_name = "services"
    aliases = ("get_service_list",)
    # 只读查询，任何等级都该能用；若按 bot 作用域，admin/user 全部被拒。
    scope = FunctionScope.CHAT
    description = "查询当前可用服务列表及服务分类。需要了解自己支持哪些功能服务时调用。"
    args: ClassVar = []

    @staticmethod
    async def call(data: FunctionCallingData):
        from ATRI.system.help.data_source import Helper

        return Helper.get_text_list()


class GetServiceInfoFunctionCalling(FunctionCalling):
    function_name = "service"
    aliases = ("get_service_info",)
    scope = FunctionScope.CHAT
    description = "查询指定服务的说明、可用命令和启用状态。"
    args: ClassVar = [
        FunctionCallingArg(name="service", _type="str", description="要查询的服务名")
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ATRI.system.help.data_source import Helper

        service = data.data.get("service", "")
        if not service:
            return "请提供服务名。"
        return Helper.service_info(service)


class GetCommandInfoFunctionCalling(FunctionCalling):
    function_name = "command"
    aliases = ("get_command_info",)
    scope = FunctionScope.CHAT
    description = "查询指定服务中某条命令的类型、说明和别名。"
    args: ClassVar = [
        FunctionCallingArg(name="service", _type="str", description="命令所属的服务名"),
        FunctionCallingArg(name="command", _type="str", description="要查询的命令名"),
    ]

    @staticmethod
    async def call(data: FunctionCallingData):
        from ATRI.system.help.data_source import Helper

        service = data.data.get("service", "")
        command = data.data.get("command", "")
        if not service or not command:
            return "请提供服务名和命令名。"
        return Helper.cmd_info(service, command)
