"""配置版本迁移：旧 config.yml 直接启动，缺项按默认补齐（R6）。

原先大版本不一致会备份后删文件并 ``sys.exit(-1)``，用户只能重配。
这里钉住四条：只补不覆盖、占位符不写入、登记表按版本施加、坏配置才拒绝启动。
"""

import yaml

from ATRI.configs import config as config_module


def _default_conf() -> dict:
    return yaml.safe_load(
        config_module._DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    )


def _filled_default(version: str = "1.0.9") -> dict:
    """把默认配置里的 ``{host}`` 这类占位符替换成向导会填的值。"""
    values = {
        "host": "127.0.0.1",
        "port": 20000,
        "superusers": ["1145141919"],
        "proxy": "",
        "timezone": "Asia/Shanghai",
        "browser": "chromium",
        "download_host": "",
        "proxy_host": "",
        "browser_channel": "",
        "username": "admin",
        "password": "secret-password",
        "secret": "x" * 32,
    }

    def walk(node):
        if isinstance(node, dict):
            # YAML 里 ``port: {port}`` 会被解析成 {"port": None}，不是字符串
            if (
                len(node) == 1
                and next(iter(node.values())) is None
                and next(iter(node)) in values
            ):
                return values[next(iter(node))]
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, str) and node.startswith("{") and node.endswith("}"):
            return values[node[1:-1]]
        return node

    conf = walk(_default_conf())
    conf["ConfigVersion"] = version
    return conf


# ------------------------------------------------------------ 纯函数


def test_fill_missing_keeps_user_values_and_skips_placeholders():
    conf = {
        "ConfigVersion": "1.0.9",
        "BotConfig": {"host": "0.0.0.0", "port": 30000},
    }

    merged, migrated, filled = config_module.migrate_config(
        conf, _default_conf(), "1.0.9", "1.1.2"
    )

    assert migrated == 0
    assert filled > 0
    assert merged["BotConfig"]["host"] == "0.0.0.0"
    assert merged["BotConfig"]["port"] == 30000
    assert merged["BotConfig"]["request_timeout"] == 30
    # 占位符不能当成默认值写进用户配置
    assert "proxy" not in merged["BotConfig"]
    # 默认文件里 ``superusers: {superusers}`` 是 YAML 流映射，同样不能写进去
    assert "superusers" not in merged["BotConfig"]
    assert merged["ConfigVersion"] == "1.1.2"


def test_migrate_does_not_downgrade_newer_config():
    conf = {"ConfigVersion": "9.9.9", "BotConfig": {"host": "127.0.0.1"}}

    merged, migrated, _ = config_module.migrate_config(
        conf, _default_conf(), "9.9.9", "1.1.2"
    )

    assert migrated == 0
    assert merged["ConfigVersion"] == "9.9.9"


def test_fill_missing_keeps_unknown_keys():
    conf = {
        "ConfigVersion": "1.0.9",
        "BotConfig": {"host": "127.0.0.1", "custom": {"keep": True}},
    }

    merged, _, _ = config_module.migrate_config(conf, _default_conf(), "1.0.9", "1.1.2")

    assert merged["BotConfig"]["custom"] == {"keep": True}


def test_migrations_apply_in_version_order(monkeypatch):
    calls = []

    def first(conf):
        calls.append("1.1.0")
        conf["BotConfig"]["from_migration"] = True

    def second(conf):
        calls.append("1.1.2")
        return conf

    monkeypatch.setattr(
        config_module,
        "_MIGRATIONS",
        {"1.1.2": second, "1.1.0": first},
    )

    merged, migrated, _ = config_module.migrate_config(
        {"ConfigVersion": "1.0.0", "BotConfig": {}},
        _default_conf(),
        "1.0.0",
        "1.1.2",
    )

    assert calls == ["1.1.0", "1.1.2"]
    assert migrated == 2
    assert merged["BotConfig"]["from_migration"] is True


# ------------------------------------------------------------ 启动路径


def test_old_config_starts_and_is_repaired(tmp_path):
    path = tmp_path / "config.yml"
    conf = _filled_default("1.0.9")
    # 模拟旧版本：整段 WebUIConfig 与段内新增键都还没有
    del conf["WebUIConfig"]
    del conf["BotConfig"]["timezone"]
    path.write_text(
        yaml.safe_dump(conf, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    instance = config_module.Config(path)

    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    target = _default_conf()["ConfigVersion"]
    assert written["ConfigVersion"] == target
    assert written["BotConfig"]["host"] == "127.0.0.1"
    assert written["BotConfig"]["timezone"] == "Asia/Shanghai"
    assert written["WebUIConfig"]["username"] == "admin"
    assert (tmp_path / "config_backup.yml").is_file()
    assert instance.config["BotConfig"]["port"] == 20000
    assert instance.config_model.BotConfig.host == "127.0.0.1"


def test_config_without_required_field_fails_loudly(tmp_path, monkeypatch):
    rolled_back = []

    def fake_rollback():
        rolled_back.append(True)
        return {"previous": "abc1234"}

    monkeypatch.setattr("ATRI.update_guard.attempt_rollback", fake_rollback)

    path = tmp_path / "config.yml"
    conf = _filled_default()
    # host 是向导填写的占位符项：没有默认值可补，属于真正无法启动的情况
    del conf["BotConfig"]["host"]
    path.write_text(
        yaml.safe_dump(conf, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    try:
        config_module.Config(path)
    except SystemExit as exc:
        assert exc.code == -1
    else:  # pragma: no cover - 正常路径不应该走到这里
        raise AssertionError("缺少必需项时应当拒绝启动")

    assert rolled_back, "启动失败时应尝试回滚到更新前的版本"

    # 拒绝启动时不能把用户的原始配置弄丢
    assert path.is_file()
