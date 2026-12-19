"""插件配置热生效（T5）：外部改文件后 reload、订阅通知与坏文件回退。

四条行为在这里钉住：

1. ``reload()`` 读回磁盘上的新值，并通知订阅者；
2. 内容没变不重复通知；
3. 坏文件 / 校验失败保留当前生效配置，坏文件被备份；
4. 订阅回调互相隔离，取消订阅后不再收到通知。
"""

from __future__ import annotations

import json

import pytest

from ATRI.configs import Field, PluginConfig
from ATRI.configs.plugin_config import plugin_config
from ATRI.dir import PLUGIN_CONFIG_DIR


class ReloadDemoConfig(PluginConfig):
    size = Field(int, 3, "数量", min=1, max=10)
    name = Field(str, "demo", "名称")


@pytest.fixture
def demo(tmp_path):
    ReloadDemoConfig.configure(tmp_path)
    service = "reload-demo"
    previous = plugin_config.get(service)
    config = ReloadDemoConfig(service)
    try:
        yield config
    finally:
        if previous is None:
            plugin_config.pop(service, None)
        else:
            plugin_config[service] = previous
        ReloadDemoConfig.configure(PLUGIN_CONFIG_DIR)


def _write(config, data: dict) -> None:
    config.path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_reload_applies_external_change_and_notifies(demo):
    seen: list[dict] = []
    demo.subscribe(lambda cfg: seen.append({"size": cfg.get("size")}))
    _write(demo, {"size": 7, "name": "changed"})

    demo.reload()

    assert demo.get("size") == 7
    assert demo.get("name") == "changed"
    assert seen == [{"size": 7}]


def test_reload_without_change_does_not_notify(demo):
    seen: list[str] = []
    demo.subscribe(lambda _cfg: seen.append("hit"))

    demo.reload()

    assert seen == []


def test_reload_corrupt_file_keeps_running_config_and_backups(demo):
    demo.set("size", 5)
    demo.path.write_text("{not json", encoding="utf-8")

    demo.reload()

    assert demo.get("size") == 5
    backups = list(demo.path.parent.glob(f"{demo.path.stem}.corrupt.*.json"))
    assert backups, "坏文件应被备份"


def test_reload_validation_failure_keeps_previous_value(demo):
    demo.set("size", 4)
    _write(demo, {"size": 99, "name": "bad"})

    demo.reload()

    assert demo.get("size") == 4
    assert demo.get("name") == "demo"


def test_reload_missing_file_falls_back_to_defaults(demo):
    demo.set("size", 8)
    demo.path.unlink()

    demo.reload()

    assert demo.get("size") == 3
    assert demo.get("name") == "demo"


def test_subscribers_are_isolated_and_unsubscribable(demo):
    calls: list[str] = []
    demo.subscribe(lambda _cfg: 1 / 0)
    unsubscribe = demo.subscribe(lambda _cfg: calls.append("second"))

    demo.set("size", 6)
    assert calls == ["second"]

    unsubscribe()
    demo.update({"size": 7})
    assert calls == ["second"]
