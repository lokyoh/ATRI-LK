from typing import Any, Literal

from pydantic import BaseModel, Field, RootModel

from ATRI.service import ServiceConfig


class PluginSwitch(BaseModel):
    """
    插件开关
    """

    service: str
    """模块"""
    status: bool
    """开关状态"""


class PluginLogLevel(BaseModel):
    """插件日志级别；``level=None`` 表示恢复跟随全局。"""

    plugin: str
    """插件名"""
    level: str | None = None
    """loguru 级别名；None 恢复默认"""


class ReloadPluginConfig(BaseModel):
    """重新从磁盘加载插件配置。"""

    service: str
    """插件名"""


class UpdateCommand(BaseModel):
    """修改单条命令的开关 / 别名。"""

    service: str
    """所属服务"""
    command: str
    """命令键（嵌套命令用 . 连接）"""
    enabled: bool | None = None
    """新的开关状态；None 表示不改"""
    aliases: list[str] | None = None
    """新的别名列表；None 表示不改"""


class CommandTarget(BaseModel):
    """定位一条命令。"""

    service: str
    command: str


class UpdatePlugin(BaseModel):
    """
    插件修改参数
    """

    service: str
    """模块"""
    configs: dict[str, Any] | None = None
    """设置项"""


class PluginInfo(BaseModel):
    """
    基本插件信息
    """

    id: int
    """插件id"""
    plugin_name: str
    """插件名称"""
    docs: str
    """描述"""
    version: str
    """版本"""
    type: str
    """类型"""
    author: str | None = None
    """作者"""
    status: bool
    """状态"""
    is_builtin: bool = False
    """是否为内置插件"""
    allow_switch: bool = True
    """是否允许开关"""
    allow_setting: bool = False
    """是否允许设置"""
    short_desc: str = ""
    """一句话简介"""
    icon: str = ""
    """图标地址"""
    links: dict[str, str] = Field(default_factory=dict)
    """相关链接"""
    platforms: list[str] = Field(default_factory=list)
    """支持的平台"""
    requires: str = ""
    """适配的框架版本"""


class UpdatePluginMeta(BaseModel):
    """编辑插件元数据与版本。"""

    service: str
    docs: str | None = None
    version: str | None = None
    author: str | None = None
    type: str | None = None
    short_desc: str | None = None
    icon: str | None = None
    links: dict[str, str] | None = None
    platforms: list[str] | None = None
    requires: str | None = None


class ServiceTypeInfo(BaseModel):
    """
    服务类型元信息（由 ``Service.ServiceType`` 动态生成）
    """

    key: str
    """稳定键，如 system / lkplugin"""
    name: str
    """枚举名，如 SYSTEM"""
    value: str
    """展示名，如 系统服务"""


class PluginCount(RootModel[dict[str, int]]):
    """
    各服务类型的插件数量

    键为 ``ServiceType.key``（枚举名小写）。新增服务类型时自动出现新键，
    不再需要改动本模型或前端。
    """


class PluginTypeList(RootModel[list[ServiceTypeInfo]]):
    """
    服务类型列表（顺序与 ``Service.ServiceType`` 定义顺序一致）
    """


class PluginDetail(PluginInfo):
    """
    插件详情
    """

    configs: ServiceConfig


class PluginRequest(BaseModel):
    service: str
    """插件服务名"""
    force: bool = False
    """强制安装 / 更新：跳过兼容性检查，更新时同时忽略「已是最新」判断"""


class InstallDependenciesPayload(BaseModel):
    """
    安装依赖
    """

    handle_type: Literal["install", "uninstall"] = Field(..., description="处理类型")
    """处理类型"""

    dependencies: list[str] = Field(..., description="依赖列表")
    """依赖列表"""
