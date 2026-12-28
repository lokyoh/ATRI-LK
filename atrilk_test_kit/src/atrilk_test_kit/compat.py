from dataclasses import dataclass
from importlib import metadata

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version


@dataclass(frozen=True)
class CompatRow:
    distribution: str
    specifier: str
    purpose: str = ""


COMPAT_MATRIX = (
    CompatRow("nonebot2", ">=2.5.0,<3.0.0", "事件、插件与消息模型"),
    CompatRow("nonebot-adapter-onebot", ">=2.4.6,<3.0.0", "OneBot v11 事件工厂"),
    CompatRow("pydantic", ">=2.8.0,<3.0.0", "假事件字段定义"),
    CompatRow("nonebug", ">=0.4.4,<0.5.0", "pytest 插件夹具与调用断言"),
    CompatRow("pytest", ">=8.0,<10.0", "测试运行器"),
    CompatRow("packaging", ">=23.0", "兼容矩阵版本判断"),
)

FRAMEWORK_MATRIX = ({"test_kit": "0.1.x", "framework": "0.26.x", "python": "3.12"},)


def installed_version(distribution: str) -> str:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return ""


def check_compatibility() -> list[str]:
    """检查当前环境是否落在兼容矩阵内，返回未满足项说明。"""
    problems: list[str] = []
    for row in COMPAT_MATRIX:
        version = installed_version(row.distribution)
        if not version:
            problems.append(f"缺少依赖 {row.distribution}（要求 {row.specifier}）")
            continue
        try:
            parsed = Version(version)
        except InvalidVersion:
            problems.append(f"{row.distribution} 版本号无法解析：{version}")
            continue
        if parsed not in SpecifierSet(row.specifier):
            problems.append(
                f"{row.distribution} {version} 不在兼容范围 {row.specifier} 内"
            )
    return problems


def assert_compatible() -> None:
    problems = check_compatibility()
    if problems:
        raise RuntimeError("测试辅助包兼容性检查未通过：" + "；".join(problems))
