import heapq
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from ATRI.version import compare_versions, parse_version

_DEP_NAME_RE = re.compile(r"^[^\s<>=!~,]+$")
_DEP_TEXT_RE = re.compile(r"^([^\s<>=!~,]+)\s*(.*)$")
_CLAUSE_RE = re.compile(r"^(==|!=|>=|<=|~=|>|<)?\s*[vV]?(\d+(?:\.\d+)*)$")


@dataclass(frozen=True)
class PluginDependency:
    name: str
    """被依赖插件标识：插件目录名 / 模块名 / Service 名 / meta.name"""
    constraint: str = ""
    """版本约束；空串表示任意版本"""


def _normalize_constraint(value, dependency: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        raise ValueError(f"依赖插件 {dependency} 的版本约束不合法：{value!r}")
    text = str(value).strip()
    if not text or text == "*":
        return ""
    _parse_clauses(text, dependency)
    return text


def _validate_name(name: str) -> str:
    if not name or not _DEP_NAME_RE.match(name):
        raise ValueError(f"插件依赖标识不合法：{name!r}")
    return name


def _parse_clauses(
    constraint: str, dependency: str = ""
) -> list[tuple[str, tuple[int, ...]]]:
    clauses: list[tuple[str, tuple[int, ...]]] = []
    for raw in str(constraint).split(","):
        piece = raw.strip()
        if not piece:
            raise ValueError(
                f"依赖插件 {dependency or '?'} 的版本约束格式不合法：{constraint!r}"
            )
        match = _CLAUSE_RE.match(piece)
        if not match:
            raise ValueError(
                f"依赖插件 {dependency or '?'} 的版本约束格式不合法：{constraint!r}"
            )
        op = match.group(1) or "=="
        parts = parse_version(match.group(2))
        if parts is None:
            raise ValueError(
                f"依赖插件 {dependency or '?'} 的版本约束格式不合法：{constraint!r}"
            )
        clauses.append((op, parts))
    return clauses


def parse_dependency_text(text: str) -> PluginDependency:
    """解析 ``"插件名 >=1.2.0"`` 这类列表简写。"""
    raw = str(text or "").strip()
    match = _DEP_TEXT_RE.match(raw)
    if not match:
        raise ValueError(f"插件依赖声明不合法：{text!r}")
    name = _validate_name(match.group(1).strip())
    constraint = _normalize_constraint(match.group(2), name)
    return PluginDependency(name=name, constraint=constraint)


def parse_requires_plugins(value) -> tuple[PluginDependency, ...]:
    """解析 ``requires_plugins``。

    兼容两种写法：

    - 映射（推荐）：``{"lkfarm": ">=1.2.0", "webapi": ""}``
    - 列表简写：``["lkfarm>=1.2.0", "webapi"]``

    版本约束可用逗号组合多个比较符，支持 ``== != >= <= ~= > <``；
    省略操作符视为 ``==``；空串或 ``*`` 表示任意版本。
    """
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        return (parse_dependency_text(text),)

    dependencies: list[PluginDependency] = []
    seen: dict[str, str] = {}
    if isinstance(value, Mapping):
        for raw_name, raw_constraint in value.items():
            name = _validate_name(str(raw_name).strip())
            constraint = _normalize_constraint(raw_constraint, name)
            previous = seen.get(name)
            if previous is not None:
                if previous != constraint:
                    raise ValueError(f"依赖插件 {name} 重复声明且版本约束不一致")
                continue
            seen[name] = constraint
            dependencies.append(PluginDependency(name=name, constraint=constraint))
        return tuple(dependencies)
    if isinstance(value, list | tuple):
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"插件依赖声明不合法：{item!r}")
            dependency = parse_dependency_text(item)
            previous = seen.get(dependency.name)
            if previous is not None:
                if previous != dependency.constraint:
                    raise ValueError(
                        f"依赖插件 {dependency.name} 重复声明且版本约束不一致"
                    )
                continue
            seen[dependency.name] = dependency.constraint
            dependencies.append(dependency)
        return tuple(dependencies)
    raise ValueError("requires_plugins 应为映射或列表")


def normalize_requires_plugins(value) -> dict[str, str]:
    """把 ``requires_plugins`` 归一成稳定的 ``{插件: 版本约束}`` 映射。"""
    return {dep.name: dep.constraint for dep in parse_requires_plugins(value)}


def _compatible_upper(bound: tuple[int, ...]) -> tuple[int, ...]:
    if len(bound) == 1:
        return (bound[0] + 1,)
    base = list(bound[:-1])
    base[-1] += 1
    return tuple(base)


def satisfies(version: str, constraint: str) -> bool:
    """检查版本号是否满足约束；无法解析版本时视为不满足。"""
    if not str(constraint or "").strip() or str(constraint).strip() == "*":
        return True
    current = parse_version(version)
    if current is None:
        return False
    for op, target in _parse_clauses(constraint):
        compared = compare_versions(current, target)
        if op == "==":
            matched = compared == 0
        elif op == "!=":
            matched = compared != 0
        elif op == ">=":
            matched = compared >= 0
        elif op == "<=":
            matched = compared <= 0
        elif op == ">":
            matched = compared > 0
        elif op == "<":
            matched = compared < 0
        else:  # ~=
            upper = _compatible_upper(target)
            matched = compared >= 0 and compare_versions(current, upper) < 0
        if not matched:
            return False
    return True


@dataclass(frozen=True)
class DependencyCheck:
    ok: bool
    reason: str = ""
    problems: tuple[str, ...] = ()


def check_dependencies(
    dependencies: tuple[PluginDependency, ...] | list[PluginDependency],
    installed: Mapping[str, str | None],
) -> DependencyCheck:
    """校验一组插件依赖。

    ``installed`` 的键是被依赖插件的标识，值为已装版本；存在但版本未知时
    值为 ``None`` 或空串。未声明版本约束时只要求插件存在。
    """
    problems: list[str] = []
    for dependency in dependencies:
        if dependency.name not in installed:
            problems.append(f"缺少依赖插件 {dependency.name}")
            continue
        raw_version = installed[dependency.name]
        version = str(raw_version).strip() if raw_version is not None else ""
        if not dependency.constraint:
            continue
        if not version:
            problems.append(
                f"无法读取依赖插件 {dependency.name} 的版本"
                f"（要求 {dependency.constraint}）"
            )
            continue
        if not satisfies(version, dependency.constraint):
            problems.append(
                f"依赖插件 {dependency.name} 的版本 {version} "
                f"不满足要求 {dependency.constraint}"
            )
    return DependencyCheck(
        ok=not problems,
        reason="；".join(problems),
        problems=tuple(problems),
    )


def installed_plugin_versions() -> dict[str, str]:
    """读取当前已加载插件的版本，并展开常见别名。

    Service 的 ``service``（展示名）、``module_name``、模块末段、以及
    ``ATRI.system.<name>`` / ``plugins.<name>`` 的插件级前缀都可作为依赖标识。
    同一别名出现多次时按服务名排序取第一条，保证结果稳定。
    """
    try:
        from ATRI.service import ServiceTools
    except Exception:
        return {}
    versions: dict[str, str] = {}
    for name in sorted(ServiceTools.service_list):
        svc = ServiceTools.service_list[name]
        version = str(getattr(svc, "_version", "") or "").strip()
        aliases = {str(getattr(svc, "service", name) or name), str(name)}
        module = str(getattr(svc, "module_name", "") or "").strip()
        if module:
            aliases.add(module)
            parts = module.split(".")
            aliases.add(parts[-1])
            if len(parts) >= 3 and parts[0] == "ATRI" and parts[1] == "system":
                aliases.add(".".join(parts[:3]))
                aliases.add(parts[2])
            elif len(parts) >= 2 and parts[0] == "plugins":
                aliases.add(".".join(parts[:2]))
                aliases.add(parts[1])
        for alias in sorted(aliases):
            if alias and alias not in versions:
                versions[alias] = version
    return versions


def service_version_for_module(module_name: str) -> str:
    """读取某个已加载插件模块下注册的 Service 版本。"""
    try:
        from ATRI.service import ServiceTools
    except Exception:
        return ""
    prefix = f"{module_name}."
    for name in sorted(ServiceTools.service_list):
        svc = ServiceTools.service_list[name]
        module = str(getattr(svc, "module_name", "") or "")
        if module != module_name and not module.startswith(prefix):
            continue
        version = str(getattr(svc, "_version", "") or "").strip()
        if version:
            return version
    return ""


@dataclass(frozen=True)
class PluginNode:
    plugin_id: str
    module: str
    aliases: tuple[str, ...] = ()
    dependencies: tuple[PluginDependency, ...] = ()
    version: str = ""
    error: str = ""


@dataclass
class LoadPlan:
    order: tuple[str, ...]
    failures: dict[str, str] = field(default_factory=dict)
    resolved: dict[str, dict[str, str | None]] = field(default_factory=dict)
    """插件 -> {依赖声明名: 本树内目标 plugin_id；外部已加载依赖为 None}"""


def _strong_components(
    vertices: set[str], adjacency: Mapping[str, set[str]]
) -> list[list[str]]:
    index = 0
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []

    def connect(node: str) -> None:
        nonlocal index
        indices[node] = index
        low[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for target in sorted(adjacency.get(node, set())):
            if target not in vertices:
                continue
            if target not in indices:
                connect(target)
                low[node] = min(low[node], low[target])
            elif target in on_stack:
                low[node] = min(low[node], indices[target])
        if low[node] == indices[node]:
            component: list[str] = []
            while True:
                item = stack.pop()
                on_stack.remove(item)
                component.append(item)
                if item == node:
                    break
            components.append(component)

    for node in sorted(vertices):
        if node not in indices:
            connect(node)
    return components


def _cycle_path(component: list[str], adjacency: Mapping[str, set[str]]) -> list[str]:
    members = set(component)
    start = min(component)
    path = [start]
    visited = {start}

    def walk(node: str) -> list[str] | None:
        for target in sorted(adjacency.get(node, set())):
            if target not in members:
                continue
            if target == start:
                return [*path, start]
            if target in visited:
                continue
            visited.add(target)
            path.append(target)
            found = walk(target)
            if found is not None:
                return found
            path.pop()
        return None

    return walk(start) or [*sorted(component), start]


def plan_load_order(
    nodes: Mapping[str, PluginNode],
    *,
    external: Mapping[str, object] | None = None,
) -> LoadPlan:
    """根据 ``requires_plugins`` 计算稳定的拓扑加载顺序并检测循环。

    - 无依赖时按 plugin_id 字典序排列，保持原加载顺序；
    - 缺失依赖、自依赖、循环依赖及其下游都会被记入 ``failures``，
      但不影响无关插件继续加载；
    - ``external`` 提供本树之外已经加载的插件别名，命中时不建树内边。
    """
    alias_map: dict[str, set[str]] = {}
    for plugin_id, node in nodes.items():
        names = {
            plugin_id,
            node.module,
            node.module.rsplit(".", 1)[-1],
            *node.aliases,
        }
        for alias in names:
            text = str(alias or "").strip()
            if text:
                alias_map.setdefault(text, set()).add(plugin_id)

    def resolve(name: str) -> tuple[str | None, str]:
        if name in nodes:
            return name, ""
        matches = alias_map.get(name)
        if not matches:
            return None, ""
        if len(matches) == 1:
            return next(iter(matches)), ""
        return None, f"依赖插件标识 {name!r} 有歧义：{'、'.join(sorted(matches))}"

    failures: dict[str, str] = {}
    resolved: dict[str, dict[str, str | None]] = {}
    dependencies: dict[str, set[str]] = {}

    for plugin_id in sorted(nodes):
        node = nodes[plugin_id]
        resolved[plugin_id] = {}
        if node.error:
            failures[plugin_id] = node.error
            continue
        problems: list[str] = []
        targets: set[str] = set()
        for dependency in node.dependencies:
            target, ambiguous = resolve(dependency.name)
            if ambiguous:
                problems.append(ambiguous)
                resolved[plugin_id][dependency.name] = None
                continue
            if target is not None:
                resolved[plugin_id][dependency.name] = target
                if target == plugin_id:
                    problems.append(f"循环依赖：{plugin_id} -> {plugin_id}")
                    continue
                targets.add(target)
                continue
            resolved[plugin_id][dependency.name] = None
            if external is not None and dependency.name in external:
                continue
            problems.append(f"缺少依赖插件 {dependency.name}")
        if problems:
            failures[plugin_id] = "；".join(problems)
        dependencies[plugin_id] = targets

    def propagate() -> None:
        changed = True
        while changed:
            changed = False
            for plugin_id in sorted(nodes):
                if plugin_id in failures:
                    continue
                missing = [
                    name
                    for name, target in resolved.get(plugin_id, {}).items()
                    if target is not None and target in failures
                ]
                if missing:
                    failures[plugin_id] = f"依赖插件 {'、'.join(missing)} 未能加载"
                    changed = True

    propagate()
    pending = set(nodes) - set(failures)
    indegree = {
        plugin_id: len(dependencies.get(plugin_id, set()) & pending)
        for plugin_id in pending
    }
    dependents: dict[str, list[str]] = {}
    for plugin_id in pending:
        for target in dependencies.get(plugin_id, set()) & pending:
            dependents.setdefault(target, []).append(plugin_id)
    ready = [plugin_id for plugin_id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        plugin_id = heapq.heappop(ready)
        order.append(plugin_id)
        for dependent in sorted(dependents.get(plugin_id, [])):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(ready, dependent)

    leftover = pending - set(order)
    if leftover:
        for component in _strong_components(leftover, dependencies):
            if len(component) <= 1:
                continue
            path = _cycle_path(component, dependencies)
            reason = f"循环依赖：{' -> '.join(path)}"
            for plugin_id in component:
                failures[plugin_id] = reason
        propagate()
        for plugin_id in sorted(pending - set(order) - set(failures)):
            missing = [
                name
                for name, target in resolved.get(plugin_id, {}).items()
                if target in failures
            ]
            failures[plugin_id] = (
                f"依赖插件 {'、'.join(missing)} 未能加载"
                if missing
                else "无法确定加载顺序（依赖未满足）"
            )

    return LoadPlan(
        order=tuple(order),
        failures={key: failures[key] for key in sorted(failures)},
        resolved=resolved,
    )
