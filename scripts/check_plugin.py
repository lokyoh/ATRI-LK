from __future__ import annotations

import argparse
import ast
import contextlib
import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = frozenset(
    {
        "__pycache__",
        ".git",
        ".site-packages",
        ".venv",
        "node_modules",
        ".ruff_cache",
        ".pytest_cache",
    }
)
VERSION_RE = re.compile(r"^[vV]?\d+(?:\.\d+)*$")
DEP_NAME_RE = re.compile(r"^[^\s<>=!~,]+$")
DEP_TEXT_RE = re.compile(r"^([^\s<>=!~,]+)\s*(.*)$")
DEP_CLAUSE_RE = re.compile(r"^(==|!=|>=|<=|~=|>|<)?\s*[vV]?(\d+(?:\.\d+)*)$")


def _dep_constraint_valid(value) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    text = str(value).strip()
    if not text or text == "*":
        return True
    for raw in text.split(","):
        if not raw.strip() or not DEP_CLAUSE_RE.match(raw.strip()):
            return False
    return True


def check_requires_plugins(meta: dict, meta_path: Path) -> list[Issue]:
    if "requires_plugins" not in meta:
        return []
    value = meta.get("requires_plugins")
    if value is None:
        return []
    issues: list[Issue] = []
    seen: dict[str, str] = {}
    if isinstance(value, Mapping):
        for raw_name, raw_constraint in value.items():
            name = str(raw_name).strip()
            if not name or not DEP_NAME_RE.match(name):
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"requires_plugins 的插件标识不合法：{raw_name!r}",
                        meta_path,
                    )
                )
                continue
            if not _dep_constraint_valid(raw_constraint):
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"依赖插件 {name} 的版本约束不合法：{raw_constraint!r}",
                        meta_path,
                    )
                )
                continue
            constraint = (
                str(raw_constraint).strip() if raw_constraint is not None else ""
            )
            if constraint == "*":
                constraint = ""
            if name in seen and seen[name] != constraint:
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"依赖插件 {name} 重复声明且版本约束不一致",
                        meta_path,
                    )
                )
            seen[name] = constraint
        return issues
    if isinstance(value, str | list | tuple):
        items = [value] if isinstance(value, str) else list(value)
        for item in items:
            if not isinstance(item, str):
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"插件依赖声明不合法：{item!r}",
                        meta_path,
                    )
                )
                continue
            match = DEP_TEXT_RE.match(item.strip())
            if not match:
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"插件依赖声明不合法：{item!r}",
                        meta_path,
                    )
                )
                continue
            name = match.group(1).strip()
            constraint = match.group(2).strip()
            if not _dep_constraint_valid(constraint):
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"依赖插件 {name} 的版本约束不合法：{constraint!r}",
                        meta_path,
                    )
                )
                continue
            if constraint == "*":
                constraint = ""
            if name in seen and seen[name] != constraint:
                issues.append(
                    Issue(
                        "error",
                        "meta-requires-plugins",
                        f"依赖插件 {name} 重复声明且版本约束不一致",
                        meta_path,
                    )
                )
            seen[name] = constraint
        return issues
    issues.append(
        Issue(
            "error",
            "meta-requires-plugins",
            "requires_plugins 应为映射或列表",
            meta_path,
        )
    )
    return issues


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    path: Path | None = None
    line: int = 0

    @property
    def is_error(self) -> bool:
        return self.severity == "error"

    def format(self, base: Path | None = None) -> str:
        label = "错误" if self.is_error else "警告"
        location = ""
        if self.path is not None:
            shown = self.path
            if base is not None:
                with contextlib.suppress(ValueError):
                    shown = self.path.relative_to(base)
            location = f"{shown}:{self.line}: " if self.line else f"{shown}: "
        return f"[{label}] {location}{self.message}"


@dataclass
class CommandClaim:
    name: str
    service: str
    command: str
    kind: str
    source: str
    line: int


@dataclass
class PluginAnalysis:
    root: Path
    services: dict[str, int] = field(default_factory=dict)
    commands: list[CommandClaim] = field(default_factory=list)


def iter_python_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix == ".py" else []
    files: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        files.append(path)
    return files


def check_meta(root: Path) -> list[Issue]:
    plugin_root = root if root.is_dir() else root.parent
    meta_path = plugin_root / "meta.yml"
    if not meta_path.is_file():
        return [Issue("error", "meta-missing", "缺少 meta.yml", meta_path)]
    try:
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        return [Issue("error", "meta-invalid", f"meta.yml 解析失败：{e}", meta_path)]
    if not isinstance(meta, dict):
        return [Issue("error", "meta-invalid", "meta.yml 顶层应为映射", meta_path)]

    issues: list[Issue] = []
    for key in ("name", "version"):
        if not str(meta.get(key) or "").strip():
            issues.append(
                Issue("error", f"meta-{key}", f"meta.yml 缺少 {key}", meta_path)
            )
    version = str(meta.get("version") or "").strip()
    if version and not VERSION_RE.match(version):
        issues.append(
            Issue(
                "error",
                "meta-version",
                f"meta.yml 的 version 格式不合法：{version!r}",
                meta_path,
            )
        )

    requires = meta.get("requires")
    legacy = meta.get("framework")
    if requires is None or not str(requires).strip():
        if legacy is not None and str(legacy).strip():
            issues.append(
                Issue(
                    "warning",
                    "meta-legacy-requires",
                    "仍在使用旧字段 framework，建议改为 requires",
                    meta_path,
                )
            )
        issues.append(
            Issue(
                "error",
                "meta-requires",
                "meta.yml 未声明 requires（兼容的框架版本）",
                meta_path,
            )
        )
    elif not VERSION_RE.match(str(requires).strip()):
        issues.append(
            Issue(
                "error",
                "meta-requires",
                f"requires 必须是单一框架版本号：{requires!r}",
                meta_path,
            )
        )
    for deprecated in ("requires_lkapi", "lkapi"):
        if meta.get(deprecated) is not None:
            issues.append(
                Issue(
                    "warning",
                    "meta-lkapi-deprecated",
                    f"{deprecated} 已弃用，插件不再校验 lkapi 版本，该字段会被忽略",
                    meta_path,
                )
            )
            break
    issues.extend(check_requires_plugins(meta, meta_path))
    return issues


class _CommandExtractor(ast.NodeVisitor):
    def __init__(self, file_path: Path):
        self.file_path = file_path
        self.env: dict[str, object] = {}
        self.service_aliases: set[str] = {"Service"}
        self.service_names: list[tuple[str, int]] = []
        self.claims: list[tuple[str, str, str, int]] = []
        self._anonymous_service = 0

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "ATRI.service":
            for alias in node.names:
                if alias.name == "Service":
                    self.service_aliases.add(alias.asname or alias.name)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        value = self._eval(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.env[target.id] = value
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None and isinstance(node.target, ast.Name):
            self.env[node.target.id] = self._eval(node.value)
        self.generic_visit(node)

    def visit_Expr(self, node: ast.Expr) -> None:
        if isinstance(node.value, ast.Call):
            self._eval(node.value)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        saved = dict(self.env)
        for stmt in node.body:
            self.visit(stmt)
        self.env = saved

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def _constant(self, node: ast.AST) -> object:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self.env.get(node.id, None)
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            values = [self._constant(item) for item in node.elts]
            if any(value is None for value in values):
                return None
            if isinstance(node, ast.Tuple):
                return tuple(values)
            if isinstance(node, ast.Set):
                return set(values)
            return list(values)
        return None

    @staticmethod
    def _join_cmd(value: object) -> str:
        if isinstance(value, tuple):
            return ".".join(str(item) for item in value)
        return str(value)

    def _service_name(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Call) and node.args:
            first = self._constant(node.args[0])
            if isinstance(first, str) and first:
                return first
        return None

    def _is_service_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        if isinstance(func, ast.Name):
            return func.id in self.service_aliases
        return isinstance(func, ast.Attribute) and func.attr == "Service"

    def _register_service(self, call: ast.Call) -> dict:
        name = self._service_name(call)
        if name:
            self.service_names.append((name, call.lineno))
        else:
            self._anonymous_service += 1
            name = f"<未命名服务#{self._anonymous_service}>"
        service = {"service": name, "main_cmd": "", "line": call.lineno}
        return service

    def _record_command(
        self,
        service_name: str,
        cmd_value: object,
        aliases_value: object,
        line: int,
    ) -> None:
        cmd = self._join_cmd(cmd_value)
        if not cmd:
            return
        self.claims.append((cmd, service_name, cmd, line))
        if isinstance(aliases_value, set | list | tuple):
            for alias in aliases_value:
                alias_text = self._join_cmd(alias)
                if alias_text and alias_text != cmd:
                    self.claims.append((alias_text, service_name, cmd, line))

    def _eval(self, node: ast.AST) -> object:
        if self._is_service_call(node):
            assert isinstance(node, ast.Call)
            return self._register_service(node)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                receiver = self._eval(func.value)
                if isinstance(receiver, dict) and "service" in receiver:
                    return self._apply(
                        receiver, func.attr, node.args, node.keywords, node.lineno
                    )
                if func.attr == "main_cmd" and node.args:
                    return self._apply(
                        {"service": "<unknown>", "main_cmd": "", "line": node.lineno},
                        func.attr,
                        node.args,
                        node.keywords,
                        node.lineno,
                    )
                if func.attr in {"on_command", "cmd_as_group"}:
                    self._apply(
                        {"service": "<unknown>", "main_cmd": "", "line": node.lineno},
                        func.attr,
                        node.args,
                        node.keywords,
                        node.lineno,
                    )
                return None
            return None
        if isinstance(node, ast.Name):
            return self.env.get(node.id)
        return self._constant(node)

    def _apply(
        self,
        service: dict,
        method: str,
        args: list,
        keywords: list,
        lineno: int,
    ) -> dict:
        if method == "main_cmd" and args:
            value = self._constant(args[0])
            if isinstance(value, str):
                service["main_cmd"] = value
            return service
        if method in {"on_command", "cmd_as_group"} and args:
            cmd_value = self._constant(args[0])
            if cmd_value is None:
                return service
            if method == "cmd_as_group":
                prefix = str(service.get("main_cmd") or "")
                cmd_text = self._join_cmd(cmd_value)
                cmd_value = f"{prefix}.{cmd_text}" if prefix else cmd_text
            aliases_value = None
            for keyword in keywords:
                if keyword.arg == "aliases":
                    aliases_value = self._constant(keyword.value)
            self._record_command(
                str(service.get("service") or "<unknown>"),
                cmd_value,
                aliases_value,
                lineno,
            )
            return service
        return service


def analyze_plugin(root: Path) -> PluginAnalysis:
    plugin_root = root if root.is_dir() else root.parent
    analysis = PluginAnalysis(root=plugin_root)
    files = iter_python_files(plugin_root)
    for file_path in files:
        try:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), str(file_path))
        except (OSError, SyntaxError):
            continue
        relative = file_path.relative_to(plugin_root).as_posix()
        extractor = _CommandExtractor(file_path)
        extractor.visit(tree)
        for name, line in extractor.service_names:
            analysis.services.setdefault(name, line)
        for name, service, command, line in extractor.claims:
            analysis.commands.append(
                CommandClaim(
                    name=name,
                    service=service,
                    command=command,
                    kind="command" if name == command else "alias",
                    source=relative,
                    line=line,
                )
            )
    return analysis


def _command_issues(analysis: PluginAnalysis, plugin_root: Path) -> list[Issue]:
    issues: list[Issue] = []
    owners: dict[str, dict[str, list[CommandClaim]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for claim in analysis.commands:
        owner = f"{claim.service}:{claim.command}"
        owners[claim.name][owner].append(claim)
    for name, claim_map in sorted(owners.items()):
        for items in claim_map.values():
            if len(items) > 1:
                claim = items[0]
                issues.append(
                    Issue(
                        "error",
                        "command-duplicate",
                        f"命令 {name!r} 重复声明",
                        plugin_root / claim.source,
                        claim.line,
                    )
                )
        if len(claim_map) > 1:
            owners_text = "、".join(sorted(claim_map))
            first = next(iter(claim_map.values()))[0]
            issues.append(
                Issue(
                    "error",
                    "command-conflict",
                    f"命令 {name!r} 与 {owners_text} 撞名",
                    plugin_root / first.source,
                    first.line,
                )
            )
    return issues


def _host_plugin_dirs(repo_root: Path) -> list[Path]:
    dirs: list[Path] = []
    for base in (repo_root / "plugins",):
        if base.is_dir():
            dirs.extend(p for p in sorted(base.iterdir()) if p.is_dir())
    for path in sorted(repo_root.glob("atrilk_plugin_*")):
        if path.is_dir():
            dirs.append(path)
    return dirs


def _collision_issues(
    analysis: PluginAnalysis, plugin_root: Path, repo_root: Path
) -> list[Issue]:
    issues: list[Issue] = []
    target = plugin_root.resolve()
    host_dirs: list[Path] = []
    system_dir = repo_root / "ATRI" / "system"
    if system_dir.is_dir():
        host_dirs.append(system_dir)
    for path in _host_plugin_dirs(repo_root):
        resolved = path.resolve()
        if (
            resolved == target
            or target in resolved.parents
            or resolved in target.parents
        ):
            continue
        host_dirs.append(path)

    if not host_dirs:
        return issues

    host_claims: dict[str, list[CommandClaim]] = defaultdict(list)
    host_services: dict[str, CommandClaim] = {}
    for host_dir in host_dirs:
        try:
            host_analysis = analyze_plugin(host_dir)
        except OSError:
            continue
        for claim in host_analysis.commands:
            host_claims[claim.name].append(claim)
        for name, line in host_analysis.services.items():
            source = host_dir.name
            host_services.setdefault(name, CommandClaim(name, "", "", "", source, line))

    seen_commands: set[str] = set()
    for claim in analysis.commands:
        if claim.name in seen_commands:
            continue
        seen_commands.add(claim.name)
        conflicts = host_claims.get(claim.name)
        if not conflicts:
            continue
        where = sorted({f"{item.service}:{item.command}" for item in conflicts})
        issues.append(
            Issue(
                "error",
                "command-conflict",
                f"命令 {claim.name!r} 与宿主/其他插件撞名：{'、'.join(where)}",
                plugin_root / claim.source,
                claim.line,
            )
        )

    for service_name in analysis.services:
        conflict = host_services.get(service_name)
        if conflict is not None:
            issues.append(
                Issue(
                    "error",
                    "service-conflict",
                    f"服务名 {service_name!r} 与宿主/其他插件重复",
                    plugin_root,
                )
            )
    return issues


def check_plugin(
    root: Path,
    *,
    repo_root: Path | None = None,
    check_conflicts: bool = True,
) -> list[Issue]:
    root = Path(root)
    if not root.exists():
        return [Issue("error", "path", f"路径不存在：{root}", root)]
    plugin_root = root if root.is_dir() else root.parent
    issues = check_meta(root)
    analysis = analyze_plugin(root)
    issues.extend(_command_issues(analysis, plugin_root))
    if check_conflicts:
        issues.extend(
            _collision_issues(analysis, plugin_root, Path(repo_root or REPO_ROOT))
        )
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="ATRI-LK 插件静态校验：meta.yml、命令重复与撞名"
    )
    parser.add_argument("paths", nargs="*", help="插件目录或文件（默认当前目录）")
    parser.add_argument(
        "--no-conflicts",
        action="store_true",
        help="只校验插件自身，不扫描宿主与其他插件的命令冲突",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="宿主仓库根目录（用于命令冲突扫描）",
    )
    args = parser.parse_args(argv)
    targets = [Path(path) for path in (args.paths or ["."])]
    failed = False
    for target in targets:
        issues = check_plugin(
            target,
            repo_root=Path(args.repo_root),
            check_conflicts=not args.no_conflicts,
        )
        print(f"检查插件：{target}")
        if not issues:
            print("  通过：未发现问题")
            continue
        for issue in issues:
            print(f"  {issue.format(target if target.is_dir() else target.parent)}")
        errors = sum(1 for issue in issues if issue.is_error)
        warnings = len(issues) - errors
        print(f"  结果：{errors} 个错误，{warnings} 个警告")
        if errors:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
