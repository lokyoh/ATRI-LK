import re
import shutil
import sys
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from time import sleep

import yaml
from nonebot.log import logger as log
from pydantic import ValidationError

from .create import init_config
from .models import BotConfig, ConfigModel, RuntimeConfig

CONFIG_DATA_PATH = Path(".") / "data" / "config"
CONFIG_DATA_PATH.mkdir(parents=True, exist_ok=True)

_DEFAULT_CONFIG_PATH = Path(".") / "res" / "default_config.yml"

#: 默认配置里给向导填的占位符（``{host}`` 这类）。补全时不能把它们写进用户配置，
#: 否则运行时拿到的就是字面量 ``{host}``。
#: 注意 YAML 里没加引号的 ``port: {port}`` 会被解析成 ``{"port": None}``，
#: 所以除了字符串形式，还要认得这种「单键空映射」。
_PLACEHOLDER_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_PLACEHOLDER_RE = re.compile(r"^\{[A-Za-z0-9_]+\}$")

#: 版本号 → 字段迁移函数。键是**目标版本**，当前版本低于它时按顺序施加。
#: 迁移函数允许原地修改并返回 None，也可以返回一份新 dict。
_MIGRATIONS: dict[str, Callable[[dict], dict | None]] = {}


def _version_tuple(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in str(version or "0").split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def _is_placeholder(value) -> bool:
    return isinstance(value, str) and bool(_PLACEHOLDER_RE.match(value))


def _is_placeholder_mapping(value) -> bool:
    """``port: {port}`` 这类 YAML 流映射：单键且值为 None。"""
    if not isinstance(value, dict) or len(value) != 1:
        return False
    key, item = next(iter(value.items()))
    return item is None and bool(_PLACEHOLDER_NAME_RE.match(str(key)))


_DROP = object()
"""递归清理默认值时表示「这一项只有占位符，补不了」。"""


def _clean_default(value):
    """去掉默认值里的占位符；整个字典都是占位符时返回 ``_DROP``。"""
    if _is_placeholder_mapping(value) or _is_placeholder(value):
        return _DROP
    if isinstance(value, dict):
        cleaned = {key: _clean_default(item) for key, item in value.items()}
        cleaned = {key: item for key, item in cleaned.items() if item is not _DROP}
        return cleaned or _DROP
    return deepcopy(value)


def _fill_missing(conf: dict, default: dict, *, skip_placeholders: bool = True) -> int:
    """把 ``default`` 里有、``conf`` 里没有的键补进去，返回补了几项。

    只补不覆盖：用户已填的值（哪怕是空串）一律保留。
    """
    filled = 0
    for key, value in default.items():
        if key not in conf:
            if skip_placeholders:
                cleaned = _clean_default(value)
                if cleaned is _DROP:
                    continue
                conf[key] = cleaned
            else:
                conf[key] = deepcopy(value)
            filled += 1
        elif isinstance(conf[key], dict) and isinstance(value, dict):
            filled += _fill_missing(
                conf[key], value, skip_placeholders=skip_placeholders
            )
    return filled


def migrate_config(
    conf: dict,
    default: dict,
    current: str,
    target: str,
) -> tuple[dict, int, int]:
    """补齐默认值并按版本施加登记表迁移。

    :return: ``(迁移后的配置, 施加的迁移数, 补全的默认项数)``
    """
    filled = _fill_missing(conf, default)

    migrated = 0
    current_t = _version_tuple(current)
    target_t = _version_tuple(target)
    for version, migration in sorted(
        _MIGRATIONS.items(), key=lambda item: _version_tuple(item[0])
    ):
        if current_t < _version_tuple(version) <= target_t:
            conf = migration(conf) or conf
            migrated += 1

    # 只有向上升级才改版本号：用户切回旧分支时，别把新配置「降级」成旧版本，
    # 否则下次回到新版本会重复施加迁移。
    if current_t < target_t:
        conf["ConfigVersion"] = target
    return conf, migrated, filled


class Config:
    def __init__(self, config_path: Path):
        self.config_path = config_path
        if not config_path.is_file():
            init_config(config_path, _DEFAULT_CONFIG_PATH)
            sleep(3)

        raw_conf = yaml.safe_load(_DEFAULT_CONFIG_PATH.read_bytes()) or {}
        conf = yaml.safe_load(config_path.read_bytes()) or {}
        if not isinstance(conf, dict):
            conf = {}

        target = str(raw_conf.get("ConfigVersion") or "0.0.0")
        current = str(conf.get("ConfigVersion") or "0.0.0")

        # 配置比程序新（切回旧分支）时原样保留：不能拿旧默认值把新版本删掉的
        # 字段又补回去，也不能把版本号写小。
        upgraded = _version_tuple(current) < _version_tuple(target)
        if _version_tuple(current) <= _version_tuple(target):
            conf, migrated, filled = migrate_config(conf, raw_conf, current, target)
        else:
            migrated = filled = 0

        try:
            self.config_model: ConfigModel = ConfigModel.model_validate(conf)
        except ValidationError as exc:
            log.error(f"config.yml 缺少无法补齐的必需项：\n{exc}")
            print(
                "!!! 你的 config.yml 缺少必需配置项，且无法用默认值补齐；"
                "请按上面的错误提示补全后重新启动。"
            )
            try:
                from ATRI.update_guard import attempt_rollback

                restored = attempt_rollback()
            except Exception:
                restored = None
            if restored:
                print(
                    "!!! 检测到上次更新后启动失败，已自动回滚到更新前的版本"
                    f"（{str(restored.get('previous', ''))[:7]}），请重新启动。"
                )
            sys.exit(-1)

        # 模型里带默认值的字段（如整段缺失的 WebUIConfig）也要落盘，
        # 这样下次启动不会再「缺一段」。未知键保持不动。
        filled += _fill_missing(
            conf, self.config_model.model_dump(), skip_placeholders=False
        )
        self.config = conf

        changed = upgraded or migrated > 0 or filled > 0
        if changed:
            shutil.copy2(config_path, config_path.with_name("config_backup.yml"))
            self.save_conf()
            detail = f"迁移 {migrated} 项、补全 {filled} 项"
            if upgraded:
                log.info(f"config.yml 已从 {current} 升级到 {target}（{detail}）")
                print(
                    f"!!! 你的 config.yml 已自动升级到 {target}（{detail}），"
                    "原文件备份为 config_backup.yml"
                )
            else:
                log.info(f"config.yml 已自动补全（版本 {current}，{detail}）")
                print(
                    f"!!! 你的 config.yml 已自动补全缺项（{detail}），"
                    "原文件备份为 config_backup.yml"
                )

    def save_conf(self):
        with open(self.config_path, "w", encoding="utf-8") as file:
            yaml.dump(
                self.config,
                file,
                allow_unicode=True,
                default_flow_style=False,
                sort_keys=False,
            )

    def get_runtime_conf(self) -> dict:
        bot_conf = BotConfig.model_validate(self.config["BotConfig"])

        return RuntimeConfig(
            host=bot_conf.host,
            port=bot_conf.port,
            debug=bot_conf.debug,
            superusers=bot_conf.superusers,
            nickname=bot_conf.nickname,
            command_start=bot_conf.command_start,
            command_sep=bot_conf.command_sep,
            session_expire_timeout=bot_conf.session_expire_timeout,
            onebot_access_token=bot_conf.access_token,
        ).model_dump()
