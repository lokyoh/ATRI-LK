"""J8/J9/J10：插件加载结果、元数据编辑与命令管理接口。"""

import asyncio

import pytest


def _endpoint(router, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"没有注册 {path}")


class TestLoadReport:
    def test_get_load_report_endpoint(self):
        from ATRI.system.webapi.api.tabs import plugin_manage

        endpoint = _endpoint(plugin_manage.router, "/plugin/get_load_report")
        res = asyncio.run(endpoint())
        assert res.suc is True
        assert isinstance(res.data, list)
        assert res.data
        assert {"name", "module", "source", "status", "error"} <= set(res.data[0])

    def test_load_plugin_with_report_records_failure(self, monkeypatch):
        from ATRI import load

        def boom(_module):
            raise RuntimeError("probe load boom")

        monkeypatch.setattr("nonebot.load_plugin", boom)
        module = "tests._probe_load_report_failure"
        try:
            with pytest.raises(RuntimeError):
                load.load_plugin_with_report("探针", module)
            report = {item["module"]: item for item in load.plugin_load_report()}
            assert report[module]["status"] == "failed"
            assert "probe load boom" in report[module]["error"]
        finally:
            load._LOAD_REPORT.pop(module, None)


class TestPluginMeta:
    def test_update_plugin_meta_persists_and_updates_runtime(
        self, monkeypatch, tmp_path
    ):
        from ATRI import plugin_meta
        from ATRI.service import Service, ServiceTools
        from ATRI.system.webapi.api.tabs import plugin_manage
        from ATRI.system.webapi.api.tabs.plugin_manage.model import UpdatePluginMeta

        monkeypatch.setattr(plugin_meta, "META_FILE", tmp_path / "plugin_meta.json")
        service_name = "帮助"
        service = ServiceTools.service_list[service_name]
        snapshot = {
            attr: getattr(service, attr)
            for attr in (
                "_docs",
                "_version",
                "_author",
                "_type",
                "_short_desc",
                "_icon",
                "_links",
                "_platforms",
                "_requires",
            )
        }
        endpoint = _endpoint(plugin_manage.router, "/plugin/update_plugin_meta")
        try:
            payload = UpdatePluginMeta(
                service=service_name,
                docs="新描述",
                version="9.9.9",
                author="测试员",
                short_desc="一句话",
                icon="https://example.com/icon.png",
                links={"homepage": "https://example.com"},
                platforms=["qq", " onebot ", ""],
                requires="0.30",
            )
            res = asyncio.run(endpoint(payload))
            assert res.suc is True
            assert res.data.version == "9.9.9"
            assert res.data.docs == "新描述"
            assert res.data.short_desc == "一句话"
            assert res.data.platforms == ["qq", "onebot"]
            assert res.data.requires == "0.30"
            saved = plugin_meta.load_meta_overrides()[service_name]
            assert saved["version"] == "9.9.9"
            assert saved["links"] == {"homepage": "https://example.com"}
            info = service.get_info()
            assert info.version == "9.9.9"
            assert info.short_desc == "一句话"

            bad = UpdatePluginMeta(service=service_name, type="不存在的类型")
            res = asyncio.run(endpoint(bad))
            assert res.suc is False

            missing = UpdatePluginMeta(service="不存在的插件", docs="x")
            res = asyncio.run(endpoint(missing))
            assert res.suc is False

            empty = UpdatePluginMeta(service=service_name)
            res = asyncio.run(endpoint(empty))
            assert res.suc is False
        finally:
            for attr, value in snapshot.items():
                setattr(service, attr, value)
            assert isinstance(service, Service)


class TestCommandApi:
    def _patch_registry(self, monkeypatch, tmp_path):
        from ATRI.command_manager import CommandRegistry
        from ATRI.system.webapi.api.tabs import plugin_manage

        registry = CommandRegistry(tmp_path / "commands.json")
        registry.register("演示", ("菜单",), "获取菜单", ["menu"])
        registry.register("演示", ("帮助",), "获取帮助", ["menu"])
        monkeypatch.setattr(plugin_manage, "command_registry", registry)
        return registry, plugin_manage

    def test_command_http_endpoints(self, monkeypatch, tmp_path):
        from ATRI.system.webapi.api.tabs.plugin_manage.model import (
            CommandTarget,
            UpdateCommand,
        )

        registry, module = self._patch_registry(monkeypatch, tmp_path)
        router = module.router

        res = asyncio.run(_endpoint(router, "/plugin/get_commands")())
        assert res.suc is True
        assert len(res.data["commands"]) == 2
        assert res.data["conflicts"]

        res = asyncio.run(
            _endpoint(router, "/plugin/update_command")(
                UpdateCommand(
                    service="演示", command="菜单", enabled=False, aliases=["m"]
                )
            )
        )
        assert res.suc is True
        assert res.data["command"]["enabled"] is False
        assert res.data["command"]["aliases"] == ["m"]

        res = asyncio.run(
            _endpoint(router, "/plugin/update_command")(
                UpdateCommand(service="演示", command="菜单")
            )
        )
        assert res.suc is False

        res = asyncio.run(
            _endpoint(router, "/plugin/reset_command")(
                CommandTarget(service="演示", command="菜单")
            )
        )
        assert res.suc is True
        assert res.data["command"]["enabled"] is True
        assert res.data["command"]["aliases"] == ["menu"]
        assert registry.get("演示", "菜单").enabled is True

        res = asyncio.run(_endpoint(router, "/plugin/reload_commands")())
        assert res.suc is True
        assert len(res.data["commands"]) == 2


def test_cmd_as_group_keeps_aliases_in_group_namespace(monkeypatch, tmp_path):
    from ATRI import service as service_module
    from ATRI.command_manager import CommandRegistry
    from ATRI.service import Service, ServiceTools

    monkeypatch.setattr(service_module, "CONFIG_DIR", tmp_path)
    registry = CommandRegistry(tmp_path / "commands.json")
    monkeypatch.setattr(service_module, "command_registry", registry)
    service_name = "单元测试分组服务"
    try:
        plugin = Service(
            service_name, "测试", "1.0", Service.ServiceType.OTHER
        ).main_cmd("单元测试组")
        plugin.cmd_as_group("喂食", "喂食一次", aliases={"喂"})
        entry = registry.get(service_name, "单元测试组.喂食")
        assert entry is not None
        assert entry.aliases == ["单元测试组.喂"]
    finally:
        ServiceTools.service_list.pop(service_name, None)
        registry.unregister_service(service_name)
