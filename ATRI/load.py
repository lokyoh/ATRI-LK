import importlib
import re
import sys
from dataclasses import asdict, dataclass
from importlib import metadata
from pathlib import Path

from ATRI import driver
from ATRI.log import log
from ATRI.utils.package_manager import PackageManager

package_requirements = {}
"""包依赖关系。{'package': ['module']}"""

SITE_PACKAGES_DIRNAME = ".site-packages"
"""插件私有依赖目录名。

装在这里的包只通过 ``sys.path`` 对当前插件可见，不会覆盖主环境或其他插件的
同名包（S13 插件依赖隔离）。
"""

_PACKAGE_NAME_SPLIT = re.compile(r"[-_.]+")


def canonical_package_name(name: str) -> str:
    """按 PEP 503 归一化包名：``My_Pkg`` 与 ``my-pkg`` 是同一个包。"""
    return _PACKAGE_NAME_SPLIT.sub("-", str(name).strip()).lower()


def plugin_site_packages(plugin_dir: str | Path) -> Path:
    """插件私有依赖目录的落点。目录不存在也可以返回，调用方自行判断。"""
    return Path(plugin_dir) / SITE_PACKAGES_DIRNAME


def activate_plugin_site_packages(plugin_dir: str | Path) -> Path | None:
    """把插件私有依赖目录放到 ``sys.path`` 最前，返回该目录；不存在时返回 None。

    ``sys.path`` 是进程级的：多个插件的私有目录会同时存在，后激活的排在前面。
    因此隔离是「按导入顺序尽力而为」——插件在模块顶层 import 依赖时最可靠，
    运行期才延迟导入的包可能受后加载插件影响。迁移期仍会回落到主环境。
    """
    site = plugin_site_packages(plugin_dir)
    if not site.is_dir():
        return None
    text = str(site)
    while text in sys.path:
        sys.path.remove(text)
    sys.path.insert(0, text)
    return site


def deactivate_plugin_site_packages(plugin_dir: str | Path) -> None:
    """卸载插件时把它的私有目录移出 ``sys.path``。"""
    text = str(plugin_site_packages(plugin_dir))
    while text in sys.path:
        sys.path.remove(text)


def installed_in_site(site: str | Path) -> set[str]:
    """列出某个 site-packages 目录里已安装的发行包名（归一化后的小写名）。"""
    site = Path(site)
    if not site.is_dir():
        return set()
    names: set[str] = set()
    try:
        for dist in metadata.distributions(path=[str(site)]):
            name = dist.metadata["Name"]
            if name:
                names.add(canonical_package_name(name))
    except Exception as e:
        log.warning(f"读取 {site} 的依赖清单失败：{e}")
    return names


def host_has_package(package_name: str) -> bool:
    """主环境是否已经装了某个包；用于迁移期判断能否回落。"""
    try:
        metadata.distribution(package_name)
    except metadata.PackageNotFoundError:
        return False
    except Exception as e:
        log.debug(f"检查主环境包 {package_name} 失败：{e}")
        return False
    return True


def _plugin_dir_for(directory: str, module_name: str) -> Path:
    """由加载目录与点分模块名反推插件目录。

    ``plugins`` + ``plugins.demo`` → ``plugins/demo``；
    ``ATRI/system`` + ``ATRI.system.foo`` → ``ATRI/system/foo``。
    """
    base = Path(directory)
    return base.joinpath(*module_name.split(".")[len(base.parts) :])


@dataclass
class PluginLoadRecord:
    """一次插件加载的结果，供 WebUI 与排障使用。"""

    name: str
    """展示名：目录名或文件名"""
    module: str
    """点分模块名"""
    source: str
    """``ATRI/system`` 或 ``plugins``"""
    status: str
    """``loaded`` / ``failed``"""
    error: str = ""
    """失败原因；成功时为空串"""


_LOAD_REPORT: dict[str, PluginLoadRecord] = {}
"""模块名 -> 加载结果。启动时由 :func:`_load_tree` 写入。"""


def plugin_load_report() -> list[dict]:
    """返回本次启动的插件加载结果（含成功与失败）。"""
    return [asdict(record) for record in _LOAD_REPORT.values()]


def record_plugin_load(
    name: str,
    module: str,
    *,
    source: str | None = None,
    status: str = "loaded",
    error: str = "",
) -> PluginLoadRecord:
    """记录一次插件加载结果（启动、商店安装、更新与热重载共用）。"""
    if source is None:
        source = "ATRI/system" if module.startswith("ATRI.system") else "plugins"
    record = PluginLoadRecord(
        name=name,
        module=module,
        source=source,
        status=status,
        error=error,
    )
    _LOAD_REPORT[module] = record
    return record


def load_plugin_with_report(plugin_name: str, module: str):
    """调用 ``nonebot.load_plugin`` 并把成功或失败写入加载报告。"""
    import nonebot

    try:
        nonebot.load_plugin(module)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        record_plugin_load(plugin_name, module, status="failed", error=error)
        raise
    record_plugin_load(plugin_name, module)
    return None


def plugin_load_failures() -> list[dict]:
    """只返回加载失败的插件，方便前台与日志直接列出。"""
    return [
        asdict(record) for record in _LOAD_REPORT.values() if record.status == "failed"
    ]


def _load_tree(directory: str, source: str) -> None:
    """逐个加载目录下的插件，并把结果写进加载报告。

    ``nonebot.load_plugins`` 会把单插件的导入异常吞进日志、只返回成功的集合，
    排障时看不出哪个插件没起来、为什么。这里用同样的 ``PluginManager`` 发现
    插件，但逐个导入并捕获异常，失败不影响其他插件。
    """
    from nonebot.plugin.manager import PluginManager, _managers

    manager = PluginManager(search_path=[directory])
    _managers.append(manager)
    for plugin_id, module_name in sorted(manager.controlled_modules.items()):
        record = PluginLoadRecord(
            name=plugin_id,
            module=module_name,
            source=source,
            status="loaded",
        )
        try:
            site = activate_plugin_site_packages(
                _plugin_dir_for(directory, module_name)
            )
            if site is not None:
                log.debug(f"插件 {plugin_id} 使用私有依赖目录 {site}")
            module = importlib.import_module(module_name)
            if getattr(module, "__plugin__", None) is None:
                raise RuntimeError("模块未注册为 NoneBot 插件")
        except Exception as e:  # 单个插件的任意失败都要兜住，不能影响其他插件
            record.status = "failed"
            record.error = f"{type(e).__name__}: {e}"
            log.opt(exception=e).error(f"插件 {plugin_id} 加载失败")
        _LOAD_REPORT[module_name] = record
    records = [r for r in _LOAD_REPORT.values() if r.source == source]
    failed = sum(1 for r in records if r.status == "failed")
    log.debug(f"{source} 插件加载完成：成功 {len(records) - failed}，失败 {failed}")


def parse_requirement_line(line: str) -> tuple[str, str] | None:
    """
    解析 requirements.txt 中的一行

    Args:
        line: requirements.txt 中的一行

    Returns:
        (包名，版本号) 元组，如果解析失败则返回 None
    """
    line = line.strip()
    # 跳过注释和空行
    if not line or line.startswith("#"):
        return None
    # 跳过以 - 开头的选项（如 -r, -e 等）
    if line.startswith("-"):
        return None
    # 匹配包名和版本（支持 ==, >=, <=, ~=, != 等操作符）
    match = re.match(r"^([a-zA-Z0-9_-]+(?:\[[a-zA-Z0-9_-]+])?)([=<>!~]+.*)?$", line)
    if match:
        package_name = match.group(1)
        # 移除可选的 extras，例如 package[extra] -> package
        base_name = re.sub(r"\[.*]", "", package_name)
        version = match.group(2) or "latest"
        return base_name.lower(), version
    return None


def check_package_installed(package_name: str, installed_packages: list[dict]) -> bool:
    """
    检查包是否已安装

    Args:
        package_name: 包名
        installed_packages: 已安装包列表

    Returns:
        是否已安装
    """
    package_name = package_name.lower()
    return any(pkg["name"].lower() == package_name for pkg in installed_packages)


def _scan_requirements(plugin_dir: Path) -> tuple[list[str], list[str]]:
    """读插件的 ``requirements.txt``，返回（声明的包，私有目录里缺的包）。

    迁移期口径：缺失的包若主环境已有，回落到主环境并记一条 warning，
    不重复安装；主环境也没有才装进插件私有目录。
    """
    requirements_file = plugin_dir / "requirements.txt"
    declared: list[str] = []
    missing: list[str] = []
    try:
        lines = requirements_file.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        log.error(f"读取 {requirements_file} 失败：{e}")
        return [], []
    installed = installed_in_site(plugin_site_packages(plugin_dir))
    for line in lines:
        parsed = parse_requirement_line(line)
        if not parsed:
            continue
        package_name, _ = parsed
        declared.append(package_name)
        if canonical_package_name(package_name) in installed:
            continue
        if host_has_package(package_name):
            log.warning(
                f"插件 {plugin_dir.name} 的依赖 {package_name} 未隔离，"
                "回落到主环境；重装该插件可迁移到插件私有目录"
            )
            continue
        missing.append(package_name)
    return declared, missing


def load_plugins():
    """加载 ``plugins/`` 下的插件，并把依赖装进各自的私有目录。"""
    log.debug("开始加载插件并检查依赖...")
    pm = PackageManager()
    plugins_dir = Path("plugins")
    if not plugins_dir.exists():
        log.warning(f"插件目录不存在：{plugins_dir}")
        return
    # 扫描 plugins 目录下的所有文件夹
    for item in sorted(plugins_dir.iterdir()):
        # 只处理文件夹且不以 _ 开头
        if not item.is_dir() or item.name.startswith("_"):
            continue
        requirements_file = item / "requirements.txt"
        if not requirements_file.exists():
            continue
        log.debug(f"检测到插件 {item.name} 有依赖文件：{requirements_file}")
        declared, missing = _scan_requirements(item)
        if missing:
            site = plugin_site_packages(item)
            log.info(f"开始为插件 {item.name} 安装隔离依赖：{missing}")
            success, message = pm.install_requirements(requirements_file, target=site)
            if success:
                log.success(f"插件 {item.name} 依赖安装成功：{site}")
            else:
                log.error(f"插件 {item.name} 依赖安装失败：{message}")
        else:
            log.debug(f"插件 {item.name} 的依赖已就绪")
        # 账本只服务迁移期的主环境卸载：私有目录里的包随插件目录一起删。
        for package_name in declared:
            owners = package_requirements.setdefault(package_name, [])
            if item.name not in owners:
                owners.append(item.name)
    _load_tree("plugins", "plugins")
    _load_tree("plugins/rss", "plugins")


def load_system():
    import ATRI.adapter  # 注册适配器
    import ATRI.auth.pipeline  # noqa: F401  注册鉴权 preprocessor
    from ATRI.event.register import register_triggers

    register_triggers()
    _load_tree("ATRI/system", "ATRI/system")


def load_atri():
    from ATRI import conf
    from ATRI.auth.migrate import init_auth_data
    from ATRI.bot.statistics import delete_outdated_statistics
    from ATRI.bot.withdraw import install_withdraw
    from ATRI.service import driver_startup
    from ATRI.utils.datetime import set_timezone

    set_timezone(conf.BotConfig.timezone)
    load_system()
    load_plugins()
    install_withdraw()
    # 必须排在 init_database 之后：ATRI.system 的 startup 钩子先注册，
    # 这里注册的钩子后执行。
    driver().on_startup(init_auth_data)
    driver().on_startup(delete_outdated_statistics)
    driver().on_startup(driver_startup)
