from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nonebot.matcher import Matcher
from nonebot.rule import Rule, command
from nonebot.typing import T_RuleChecker

from ATRI.dir import CONFIG_DIR
from ATRI.log import log


@dataclass
class CommandEntry:
    """一条已注册命令的运行时状态。"""

    service: str
    command: str
    """持久化键，嵌套命令用 ``.`` 连接，例如 ``管理.关闭``"""
    cmd_tuple: tuple[str, ...]
    docs: str = ""
    default_aliases: list[str] = field(default_factory=list)
    enabled: bool = True
    aliases: list[str] = field(default_factory=list)
    matcher: type[Matcher] | None = None
    extra_rule: Rule | T_RuleChecker | None = None


class CommandRegistry:
    """命令级开关、别名与冲突表。

    状态统一保存在 ``data/config/commands.json``：

    .. code-block:: json

        {
          "services": {
            "帮助": {
              "菜单": {"enabled": true, "aliases": ["menu"]}
            }
          }
        }

    只在用户改动（开关 / 别名）时写盘，启动时不覆盖已有文件。
    """

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else CONFIG_DIR / "commands.json"
        self._entries: dict[tuple[str, str], CommandEntry] = {}
        self._data: dict[str, Any] = {"services": {}}
        self._loaded = False

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------

    def configure(self, path: Path) -> None:
        """切换到另一个状态文件；已注册命令保留，重新按新文件解析状态。"""
        self.path = Path(path)
        self.reload()

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as e:
            log.warning(f"命令配置损坏: {e}，使用默认状态")
            return
        if not isinstance(raw, dict):
            log.warning("命令配置顶层必须是对象，使用默认状态")
            return
        services = raw.get("services")
        if isinstance(services, dict):
            self._data = {"services": services}
        else:
            log.warning("命令配置缺少 services 对象，使用默认状态")

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _saved(self, service: str, command: str) -> dict[str, Any] | None:
        self._load()
        services = self._data.get("services")
        if not isinstance(services, dict):
            return None
        items = services.get(service)
        if not isinstance(items, dict):
            return None
        saved = items.get(command)
        return saved if isinstance(saved, dict) else None

    def _persist(self, entry: CommandEntry) -> None:
        services = self._data.setdefault("services", {})
        items = services.setdefault(entry.service, {})
        items[entry.command] = {
            "enabled": bool(entry.enabled),
            "aliases": list(entry.aliases),
        }
        self._save()

    # ------------------------------------------------------------------
    # 注册与规则
    # ------------------------------------------------------------------

    def register(
        self,
        service: str,
        cmd_tuple: tuple[str, ...],
        docs: str,
        default_aliases: list[str],
    ) -> CommandEntry:
        command_key = ".".join(map(str, cmd_tuple))
        saved = self._saved(service, command_key)
        aliases = list(default_aliases)
        enabled = True
        if saved is not None:
            enabled = bool(saved.get("enabled", True))
            saved_aliases = saved.get("aliases")
            if isinstance(saved_aliases, list):
                aliases = [str(item) for item in saved_aliases if str(item).strip()]
        entry = CommandEntry(
            service=service,
            command=command_key,
            cmd_tuple=tuple(cmd_tuple),
            docs=docs,
            default_aliases=list(default_aliases),
            enabled=enabled,
            aliases=self._normalize_aliases(command_key, aliases),
        )
        self._entries[(service, command_key)] = entry
        return entry

    def bind(
        self,
        service: str,
        command_key: str,
        matcher: type[Matcher],
        extra_rule: Rule | T_RuleChecker | None,
    ) -> None:
        entry = self._entries.get((service, command_key))
        if entry is None:
            return
        entry.matcher = matcher
        entry.extra_rule = extra_rule

    def unregister_service(self, service: str) -> None:
        for key in [key for key in self._entries if key[0] == service]:
            self._entries.pop(key, None)

    def get(self, service: str, command: str) -> CommandEntry | None:
        return self._entries.get((service, command))

    def _enabled_rule(self, entry: CommandEntry) -> Rule:
        async def _check() -> bool:
            current = self._entries.get((entry.service, entry.command))
            return current.enabled if current is not None else entry.enabled

        return Rule(_check)

    def _rule_commands(self, entry: CommandEntry) -> list[str]:
        """规则里按整条字符串注册命令。

        本项目习惯把分组命令写成 ``主命令.子命令``（如 ``agent.任务列表``），
        它是一整条命令而不是 nonebot 的多段命令，所以这里不再按 ``.`` 拆分。
        """
        commands = [entry.command]
        for alias in entry.aliases:
            if alias and alias not in commands:
                commands.append(alias)
        return commands

    def build_rule(
        self, entry: CommandEntry, extra_rule: Rule | T_RuleChecker | None = None
    ) -> Rule:
        return (
            Rule()
            & command(*self._rule_commands(entry))
            & self._enabled_rule(entry)
            & (extra_rule or Rule())
        )

    # ------------------------------------------------------------------
    # 修改
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_aliases(command_key: str, aliases: list[str]) -> list[str]:
        result: list[str] = []
        for item in aliases:
            alias = str(item or "").strip()
            if not alias or alias == command_key:
                continue
            if any(char.isspace() for char in alias):
                raise ValueError(f"命令别名不能包含空白：{alias}")
            if alias not in result:
                result.append(alias)
        return result

    def set_enabled(self, service: str, command: str, enabled: bool) -> CommandEntry:
        entry = self._require(service, command)
        entry.enabled = bool(enabled)
        self._persist(entry)
        self._sync_service(entry)
        return entry

    def set_aliases(
        self, service: str, command: str, aliases: list[str]
    ) -> CommandEntry:
        entry = self._require(service, command)
        entry.aliases = self._normalize_aliases(entry.command, aliases)
        self._persist(entry)
        if entry.matcher is not None:
            entry.matcher.rule = self.build_rule(entry, entry.extra_rule)
        self.rebuild_trie()
        self._sync_service(entry)
        return entry

    def reset(self, service: str, command: str) -> CommandEntry:
        """恢复某条命令的默认开关与别名。"""
        entry = self._require(service, command)
        entry.enabled = True
        entry.aliases = list(entry.default_aliases)
        self._persist(entry)
        if entry.matcher is not None:
            entry.matcher.rule = self.build_rule(entry, entry.extra_rule)
        self.rebuild_trie()
        self._sync_service(entry)
        return entry

    def reload(self) -> None:
        """重新读取 ``commands.json``，并把变化应用到已注册命令。"""
        self._data = {"services": {}}
        self._loaded = False
        self._load()
        changed = False
        for entry in self._entries.values():
            saved = self._saved(entry.service, entry.command)
            old_enabled = entry.enabled
            old_aliases = list(entry.aliases)
            if saved is None:
                entry.enabled = True
                entry.aliases = list(entry.default_aliases)
            else:
                entry.enabled = bool(saved.get("enabled", True))
                saved_aliases = saved.get("aliases")
                if isinstance(saved_aliases, list):
                    try:
                        entry.aliases = self._normalize_aliases(
                            entry.command, [str(item) for item in saved_aliases]
                        )
                    except ValueError as e:
                        log.warning(f"命令 {entry.command} 的别名无效：{e}")
                else:
                    entry.aliases = list(entry.default_aliases)
            if entry.enabled != old_enabled or entry.aliases != old_aliases:
                changed = True
                if entry.aliases != old_aliases and entry.matcher is not None:
                    entry.matcher.rule = self.build_rule(entry, entry.extra_rule)
            self._sync_service(entry)
        if changed:
            self.rebuild_trie()

    def _require(self, service: str, command: str) -> CommandEntry:
        entry = self._entries.get((service, command))
        if entry is None:
            raise ValueError(f"命令不存在：{service}:{command}")
        return entry

    def _sync_service(self, entry: CommandEntry) -> None:
        from ATRI.service import ServiceTools

        service = ServiceTools.service_list.get(entry.service)
        if service is None:
            return
        info = service._cmd_list.get(entry.command)
        if isinstance(info, dict):
            info["enabled"] = entry.enabled
            info["aliases"] = list(entry.aliases)

    def rebuild_trie(self) -> None:
        from ATRI.service import Service

        Service.rebuild_command_trie()

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def describe(self) -> list[dict[str, Any]]:
        return [
            {
                "service": entry.service,
                "command": entry.command,
                "docs": entry.docs,
                "enabled": entry.enabled,
                "aliases": list(entry.aliases),
                "default_aliases": list(entry.default_aliases),
            }
            for entry in sorted(
                self._entries.values(), key=lambda item: (item.service, item.command)
            )
        ]

    def conflicts(self) -> list[dict[str, Any]]:
        """同名命令 / 别名被多个服务占用的清单。"""
        owners: dict[str, dict[str, set[str]]] = {}
        for entry in self._entries.values():
            owner = f"{entry.service}:{entry.command}"
            claims = {entry.command: "command"}
            for alias in entry.aliases:
                claims.setdefault(alias, "alias")
            for name, kind in claims.items():
                bucket = owners.setdefault(name, {"command": set(), "alias": set()})
                bucket[kind].add(owner)

        result: list[dict[str, Any]] = []
        for name, bucket in sorted(owners.items()):
            all_owners = bucket["command"] | bucket["alias"]
            if len(all_owners) <= 1:
                continue
            result.append(
                {
                    "name": name,
                    "kind": "command" if len(bucket["command"]) > 1 else "alias",
                    "owners": sorted(all_owners),
                }
            )
        return result


command_registry = CommandRegistry()
