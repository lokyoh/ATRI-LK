"""T6 生命周期钩子：注册表、消息到达、发送前、配置变更与启停清理。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from nonebot.exception import IgnoredException

from ATRI import hooks
from ATRI.adapter.channel import Channel, SendOutcome


@pytest.fixture(autouse=True)
def _clean_hooks():
    hooks.hooks.clear()
    yield
    hooks.hooks.clear()


def _service(name: str):
    from ATRI.service import Service, ServiceTools

    ServiceTools.service_list.pop(name, None)
    return Service(name, "测试服务", "1.0.0", Service.ServiceType.OTHER)


def _cleanup_service(name: str) -> None:
    from ATRI import hooks as atri_hooks
    from ATRI.service import ServiceTools

    ServiceTools.service_list.pop(name, None)
    atri_hooks.clear_owner(name)


# ------------------------------------------------------------ 注册表


def test_register_priority_dedupe_and_unhook():
    seen: list[str] = []

    def late(_ctx):
        seen.append("late")

    async def early(_ctx):
        seen.append("early")

    first = hooks.register(hooks.HOOK_BEFORE_SEND, late, owner="demo", priority=200)
    async_handle = hooks.register(
        hooks.HOOK_BEFORE_SEND, early, owner="demo", priority=10
    )
    duplicate = hooks.register(hooks.HOOK_BEFORE_SEND, late, owner="demo", priority=1)

    assert isinstance(first, hooks.HookHandle)
    assert duplicate.func is late
    assert len(hooks.hooks.registrations(hooks.HOOK_BEFORE_SEND)) == 2

    ctx = hooks.OutgoingContext(messages=["x"])
    asyncio.run(hooks.dispatch_before_send(ctx))
    assert seen == ["early", "late"]

    async_handle.unsubscribe()
    seen.clear()
    asyncio.run(hooks.dispatch_before_send(ctx))
    assert seen == ["late"]

    assert hooks.unhook(hooks.HOOK_BEFORE_SEND, late, owner="demo") == 1
    assert hooks.hooks.registrations(hooks.HOOK_BEFORE_SEND) == ()


def test_unknown_hook_and_non_callable_rejected():
    with pytest.raises(ValueError):
        hooks.register("unknown.hook", lambda ctx: None)
    with pytest.raises(TypeError):
        hooks.register(hooks.HOOK_BEFORE_SEND, "not-callable")


def test_before_send_rewrites_cancels_and_isolates_errors():
    def boom(_ctx):
        raise RuntimeError("坏插件")

    def rewrite(ctx):
        return [message.replace("旧", "新") for message in ctx.messages]

    def cancel(_ctx):
        return []

    hooks.register(hooks.HOOK_BEFORE_SEND, boom, owner="bad")
    hooks.register(hooks.HOOK_BEFORE_SEND, rewrite, owner="good", priority=10)

    ctx = hooks.OutgoingContext(messages=["旧内容"])
    result = asyncio.run(hooks.dispatch_before_send(ctx))
    assert result == ["新内容"]
    assert ctx.changed is True

    hooks.hooks.clear()
    hooks.register(hooks.HOOK_BEFORE_SEND, cancel, owner="block")
    ctx = hooks.OutgoingContext(messages=["不要发"])
    result = asyncio.run(hooks.dispatch_before_send(ctx))
    assert result == []
    assert ctx.cancelled is True


def test_before_send_supports_string_result_and_inplace_mutation():
    def single(_ctx):
        return "替换"

    hooks.register(hooks.HOOK_BEFORE_SEND, single, owner="one")
    ctx = hooks.OutgoingContext(messages=["原"])
    assert asyncio.run(hooks.dispatch_before_send(ctx)) == ["替换"]

    hooks.hooks.clear()

    def mutate(ctx):
        ctx.messages[0] = ctx.messages[0].upper()

    hooks.register(hooks.HOOK_BEFORE_SEND, mutate, owner="two")
    ctx = hooks.OutgoingContext(messages=["abc"])
    assert asyncio.run(hooks.dispatch_before_send(ctx)) == ["ABC"]


def test_clear_owner_only_removes_that_owner():
    cb1 = lambda ctx: None  # noqa: E731
    cb2 = lambda ctx: None  # noqa: E731
    hooks.register(hooks.HOOK_BEFORE_SEND, cb1, owner="a")
    hooks.register(hooks.HOOK_BEFORE_SEND, cb2, owner="b")

    assert hooks.clear_owner("a") == 1
    regs = hooks.hooks.registrations(hooks.HOOK_BEFORE_SEND)
    assert [item.owner for item in regs] == ["b"]


# ------------------------------------------------------------ message.received


class FakeBot:
    self_id = "10000"


class FakeEvent:
    def __init__(self, user_id: str = "123", group_id: str = "456", kind=""):
        self.user_id = user_id
        self.group_id = group_id
        self._kind = kind

    def get_type(self):
        return self._kind


def test_incoming_hook_sees_trace_id_and_can_stop():
    from ATRI.auth.pipeline import trace_preprocessor

    seen: list[dict] = []

    def incoming(ctx):
        seen.append(
            {
                "trace_id": ctx.trace_id,
                "state": ctx.state,
                "user": ctx.event.user_id,
            }
        )
        ctx.state["hooked"] = True
        return False

    hooks.register(hooks.HOOK_MESSAGE_RECEIVED, incoming, owner="demo")
    state: dict = {}
    event = FakeEvent()

    with pytest.raises(IgnoredException):
        asyncio.run(trace_preprocessor(state, FakeBot(), event))

    assert seen and seen[0]["trace_id"]
    assert state["hooked"] is True
    assert state["atri_trace"].trace_id == seen[0]["trace_id"]


def test_incoming_hook_skips_meta_and_self_messages():
    from ATRI.auth.pipeline import trace_preprocessor

    calls: list[str] = []
    hooks.register(
        hooks.HOOK_MESSAGE_RECEIVED,
        lambda ctx: calls.append(ctx.event.user_id),
        owner="demo",
    )

    asyncio.run(trace_preprocessor({}, FakeBot(), FakeEvent(kind="meta_event")))
    asyncio.run(trace_preprocessor({}, FakeBot(), FakeEvent(user_id="10000")))

    assert calls == []


def test_incoming_hook_error_is_isolated():
    from ATRI.auth.pipeline import trace_preprocessor

    seen: list[str] = []

    def boom(_ctx):
        raise RuntimeError("钩子坏了")

    hooks.register(hooks.HOOK_MESSAGE_RECEIVED, boom, owner="bad", priority=10)
    hooks.register(
        hooks.HOOK_MESSAGE_RECEIVED,
        lambda _ctx: seen.append("next"),
        owner="good",
    )
    state: dict = {}
    asyncio.run(trace_preprocessor(state, FakeBot(), FakeEvent()))

    assert seen == ["next"]
    assert "atri_trace" in state


# ------------------------------------------------------------ message.before_send


class FakeChannel(Channel):
    mtype = 0

    def __init__(self):
        self.sent: list[str] = []

    async def _send_once(self, message) -> None:
        self.sent.append(message)


def test_channel_send_text_runs_hook_once_and_cancel_returns_not_sent():
    calls: list[list[str]] = []

    def rewrite(ctx):
        calls.append(list(ctx.messages))
        return [f"【{message}】" for message in ctx.messages]

    hooks.register(hooks.HOOK_BEFORE_SEND, rewrite, owner="demo")
    channel = FakeChannel()
    result = asyncio.run(channel.send_text("你好"))

    assert result.outcome is SendOutcome.SENT
    assert channel.sent == ["【你好】"]
    assert calls == [["你好"]]


def test_channel_send_text_can_cancel_and_bypass_hooks():
    hooks.register(
        hooks.HOOK_BEFORE_SEND,
        lambda _ctx: [],
        owner="demo",
    )
    channel = FakeChannel()
    result = asyncio.run(channel.send_text("你好"))
    assert result.outcome is SendOutcome.NOT_SENT
    assert channel.sent == []

    bypass = asyncio.run(channel.send_text("你好", apply_hooks=False))
    assert bypass.outcome is SendOutcome.SENT
    assert channel.sent == ["你好"]


def test_outbox_decorate_text_uses_before_send_hooks():
    from ATRI.system.agent.agent.outbox import ChatOutbox

    hooks.register(
        hooks.HOOK_BEFORE_SEND,
        lambda ctx: [message.upper() for message in ctx.messages],
        owner="demo",
    )
    outbox = ChatOutbox(inter_message_delay=0)
    job = SimpleNamespace(data=SimpleNamespace(chat_id="123"))

    result = asyncio.run(outbox._decorate_text(job, ["hello", "world"]))
    assert result == ["HELLO", "WORLD"]


def test_channel_send_markdown_runs_hook_once(monkeypatch):
    async def fake_md_to_pic(_document):
        return "image.png"

    monkeypatch.setattr(
        "ATRI.system.htmlrender.md_to_pic", fake_md_to_pic, raising=False
    )
    calls: list[list[str]] = []

    def rewrite(ctx):
        calls.append(list(ctx.messages))
        return [ctx.messages[0] + "\n\n改写"]

    hooks.register(hooks.HOOK_BEFORE_SEND, rewrite, owner="demo")
    channel = FakeChannel()
    result = asyncio.run(channel.send_markdown("# 标题\n\n正文"))

    assert result.outcome is SendOutcome.SENT
    assert len(channel.sent) == 1
    assert calls == [["# 标题\n\n正文"]]


def test_outbox_markdown_rewrite_runs_hook_once(monkeypatch):
    from ATRI.adapter.channel import sent
    from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob

    calls: list[list[str]] = []

    def rewrite(ctx):
        calls.append(list(ctx.messages))
        return [ctx.messages[0].replace("正文", "改后")]

    hooks.register(hooks.HOOK_BEFORE_SEND, rewrite, owner="demo")
    monkeypatch.setattr(
        ChatOutbox,
        "_config_value",
        staticmethod(lambda _key, default: default),
    )
    outbox = ChatOutbox(inter_message_delay=0)
    sender = SimpleNamespace(payloads=[], md_refs=[])

    async def send(payload):
        sender.payloads.append(payload)
        return sent()

    sender.send = send
    history = SimpleNamespace(responses=[], add_response=lambda _t: None)
    data = SimpleNamespace(
        chat_id="123",
        sender=sender,
        current_history=history,
        mtype=0,
    )
    job = ReplyJob(
        kind="markdown",
        payload={"title": "标题", "body": "正文"},
        data=data,
    )

    result = asyncio.run(outbox._send_markdown(job, {"title": "标题", "body": "正文"}))

    assert result.outcome is SendOutcome.SENT
    assert calls == [["# 标题\n\n正文"]]
    assert sender.payloads == ["# 标题\n\n改后"]


def test_outbox_unchanged_markdown_skips_channel_hooks(monkeypatch):
    from ATRI.adapter.channel import sent
    from ATRI.system.agent.agent import function_calling_utils
    from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob

    calls: list[list[str]] = []
    hooks.register(
        hooks.HOOK_BEFORE_SEND,
        lambda ctx: calls.append(list(ctx.messages)),
        owner="demo",
    )
    monkeypatch.setattr(
        ChatOutbox,
        "_config_value",
        staticmethod(lambda _key, default: default),
    )
    captured: dict = {}

    async def fake_send_markdown(data, payload, *, apply_hooks=True):
        captured["apply_hooks"] = apply_hooks
        return "x.md", sent()

    monkeypatch.setattr(
        function_calling_utils,
        "send_markdown_document",
        fake_send_markdown,
    )
    outbox = ChatOutbox(inter_message_delay=0)
    sender = SimpleNamespace(md_refs=[])
    history = SimpleNamespace(responses=[], add_response=lambda _t: None)
    data = SimpleNamespace(
        chat_id="123",
        sender=sender,
        current_history=history,
        mtype=0,
    )
    job = ReplyJob(
        kind="markdown",
        payload={"title": "标题", "body": "正文"},
        data=data,
    )

    result = asyncio.run(outbox._send_markdown(job, {"title": "标题", "body": "正文"}))

    assert result.outcome is SendOutcome.SENT
    assert calls == [["# 标题\n\n正文"]]
    assert captured == {"apply_hooks": False}


# ------------------------------------------------------------ config.changed


def test_config_change_hook_gets_source_and_changed_keys(tmp_path):
    from ATRI.configs import Field, PluginConfig
    from ATRI.configs.plugin_config import plugin_config
    from ATRI.dir import PLUGIN_CONFIG_DIR

    class DemoConfig(PluginConfig):
        size = Field(int, 3, "数量", min=1, max=10)
        name = Field(str, "demo", "名称")

    DemoConfig.configure(tmp_path)
    service_name = "hooks-config-demo"
    previous = plugin_config.get(service_name)
    seen: list[tuple[str, tuple[str, ...], int]] = []

    def on_change(ctx):
        seen.append((ctx.source, ctx.changed, ctx.config.get("size")))

    try:
        config = DemoConfig(service_name)
        hooks.register(hooks.HOOK_CONFIG_CHANGED, on_change, owner=service_name)
        config.set("size", 5)
        config.update({"size": 6})
        config.path.write_text('{"size": 7, "name": "demo"}', encoding="utf-8")
        config.reload()
    finally:
        hooks.clear_owner(service_name)
        DemoConfig.configure(PLUGIN_CONFIG_DIR)
        if previous is None:
            plugin_config.pop(service_name, None)
        else:
            plugin_config[service_name] = previous

    assert seen == [
        ("set", ("size",), 5),
        ("update", ("size",), 6),
        ("reload", ("size",), 7),
    ]


def test_config_change_async_hook_is_scheduled_and_broken_hook_isolated(tmp_path):
    from ATRI.configs import Field, PluginConfig
    from ATRI.configs.plugin_config import plugin_config
    from ATRI.dir import PLUGIN_CONFIG_DIR

    class AsyncConfig(PluginConfig):
        size = Field(int, 1, "数量", min=1, max=10)

    AsyncConfig.configure(tmp_path)
    service_name = "hooks-config-async"
    previous = plugin_config.get(service_name)
    seen: list[str] = []

    async def on_change(ctx):
        await asyncio.sleep(0)
        seen.append(f"{ctx.source}:{ctx.config.get('size')}")

    def bad(_ctx):
        raise RuntimeError("坏配置钩子")

    try:
        config = AsyncConfig(service_name)
        hooks.register(hooks.HOOK_CONFIG_CHANGED, bad, owner="bad")
        hooks.register(hooks.HOOK_CONFIG_CHANGED, on_change, owner=service_name)

        async def main():
            config.set("size", 4)
            await asyncio.sleep(0)

        asyncio.run(main())
    finally:
        hooks.hooks.clear()
        AsyncConfig.configure(PLUGIN_CONFIG_DIR)
        if previous is None:
            plugin_config.pop(service_name, None)
        else:
            plugin_config[service_name] = previous

    assert seen == ["set:4"]


def test_config_change_async_hook_without_loop_is_skipped(tmp_path):
    from ATRI.configs import Field, PluginConfig
    from ATRI.configs.plugin_config import plugin_config
    from ATRI.dir import PLUGIN_CONFIG_DIR

    class SyncLoopConfig(PluginConfig):
        size = Field(int, 1, "数量", min=1, max=10)

    SyncLoopConfig.configure(tmp_path)
    service_name = "hooks-config-no-loop"
    previous = plugin_config.get(service_name)
    seen: list[str] = []

    async def async_hook(_ctx):
        seen.append("async")

    try:
        config = SyncLoopConfig(service_name)
        hooks.register(hooks.HOOK_CONFIG_CHANGED, async_hook, owner=service_name)
        hooks.register(
            hooks.HOOK_CONFIG_CHANGED,
            lambda _ctx: seen.append("sync"),
            owner=service_name,
        )
        config.set("size", 2)
    finally:
        hooks.clear_owner(service_name)
        SyncLoopConfig.configure(PLUGIN_CONFIG_DIR)
        if previous is None:
            plugin_config.pop(service_name, None)
        else:
            plugin_config[service_name] = previous

    assert seen == ["sync"]


def test_config_change_ignores_unchanged_and_bad_reload(tmp_path):
    from ATRI.configs import Field, PluginConfig
    from ATRI.configs.plugin_config import plugin_config
    from ATRI.dir import PLUGIN_CONFIG_DIR

    class ReloadHookConfig(PluginConfig):
        size = Field(int, 3, "数量", min=1, max=10)
        name = Field(str, "demo", "名称")

    ReloadHookConfig.configure(tmp_path)
    service_name = "hooks-config-reload"
    previous = plugin_config.get(service_name)
    seen: list[tuple[str, tuple[str, ...]]] = []

    try:
        config = ReloadHookConfig(service_name)
        hooks.register(
            hooks.HOOK_CONFIG_CHANGED,
            lambda ctx: seen.append((ctx.source, ctx.changed)),
            owner=service_name,
        )
        config.reload()
        config.path.write_text("{not json", encoding="utf-8")
        config.reload()
        config.path.write_text('{"size": 99, "name": "bad"}', encoding="utf-8")
        config.reload()
        config.path.write_text('{"size": 5, "name": "demo"}', encoding="utf-8")
        config.reload()
    finally:
        hooks.clear_owner(service_name)
        ReloadHookConfig.configure(PLUGIN_CONFIG_DIR)
        if previous is None:
            plugin_config.pop(service_name, None)
        else:
            plugin_config[service_name] = previous

    assert seen == [("reload", ("size",))]


# ------------------------------------------------------------ 热重载与生命周期


def test_runtime_unload_clears_owner_hooks(tmp_path, monkeypatch):
    from ATRI.system.plugin_store import runtime

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        runtime.PluginRuntimeManager,
        "resolve_plugin_name",
        staticmethod(lambda _name: "plugins.demo"),
    )
    monkeypatch.setattr(
        runtime.service.ServiceTools,
        "get_service",
        staticmethod(lambda _name: None),
        raising=False,
    )
    monkeypatch.setattr(runtime.service.ServiceTools, "service_list", {}, raising=False)
    hooks.register(
        hooks.HOOK_MESSAGE_RECEIVED,
        lambda _ctx: None,
        owner="演示",
    )
    hooks.register(
        hooks.HOOK_BEFORE_SEND,
        lambda _ctx: None,
        owner="演示",
    )

    asyncio.run(runtime.PluginRuntimeManager.unload_plugin("演示"))

    assert hooks.hooks.registrations(hooks.HOOK_MESSAGE_RECEIVED) == ()
    assert hooks.hooks.registrations(hooks.HOOK_BEFORE_SEND) == ()


# ------------------------------------------------------------ 生命周期与 Service


def test_service_hook_methods_and_unload_cleanup():
    from ATRI.service import Service

    name = "hooks-service-test"
    service = _service(name)
    seen: list[str] = []

    @service.on_before_send
    def rewrite(ctx):
        return ["改写"]

    @service.on_config_change(priority=10)
    def configured(_ctx):
        seen.append("config")

    assert service.unhook(hooks.HOOK_BEFORE_SEND, rewrite) == 1

    @service.on_before_send
    def rewrite_again(ctx):
        return ["再次改写"]

    @service.on_unload
    def bad_unload():
        raise RuntimeError("卸载回调坏了")

    @service.on_unload
    def good_unload():
        seen.append("unloaded")

    try:
        asyncio.run(service.unload())
    finally:
        _cleanup_service(name)

    assert seen == ["unloaded"]
    assert hooks.hooks.registrations(hooks.HOOK_BEFORE_SEND) == ()
    assert hooks.hooks.registrations(hooks.HOOK_CONFIG_CHANGED) == ()
    assert isinstance(service, Service)


def test_service_on_startup_shutdown_and_async_lifecycle(monkeypatch):
    from ATRI import service as service_module
    from ATRI.service import Service

    class FakeDriver:
        def __init__(self):
            self.startup = []
            self.shutdown = []

        def on_startup(self, func):
            self.startup.append(func)

        def on_shutdown(self, func):
            self.shutdown.append(func)

    fake = FakeDriver()
    monkeypatch.setattr(service_module, "driver", lambda: fake)
    name = "hooks-lifecycle-test"
    service = _service(name)
    seen: list[str] = []
    previous_started = Service.driver_started

    try:

        @service.on_startup
        def sync_start():
            seen.append("sync-start")

        @service.on_shutdown
        async def async_stop():
            await asyncio.sleep(0)
            seen.append("async-stop")

        assert len(fake.startup) == 1
        asyncio.run(fake.startup[0]())
        assert seen == ["sync-start"]

        asyncio.run(fake.shutdown[0]())
        assert seen == ["sync-start", "async-stop"]

        Service.driver_started = True

        async def main():
            @service.on_startup
            async def async_start():
                seen.append("async-start")

            await asyncio.sleep(0)

        asyncio.run(main())
        assert "async-start" in seen
    finally:
        Service.driver_started = previous_started
        _cleanup_service(name)


def test_service_lifecycle_callback_errors_are_isolated(monkeypatch):
    from ATRI import service as service_module

    class FakeDriver:
        def __init__(self):
            self.startup = []

        def on_startup(self, func):
            self.startup.append(func)

        def on_shutdown(self, func):
            pass

    fake = FakeDriver()
    monkeypatch.setattr(service_module, "driver", lambda: fake)
    name = "hooks-lifecycle-errors"
    service = _service(name)
    seen: list[str] = []
    try:

        @service.on_startup
        def first():
            raise RuntimeError("启动失败")

        @service.on_startup
        def second():
            seen.append("ok")

        for callback in fake.startup:
            asyncio.run(callback())
    finally:
        _cleanup_service(name)

    assert seen == ["ok"]
