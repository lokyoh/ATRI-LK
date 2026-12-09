"""审计修复：聊天入口只要求思考模型。"""

import pytest


def _cfg(service="__audit_probe__", auto_save=False):
    from ATRI.system.agent.config import AgentConfig

    return AgentConfig(service, auto_save=auto_save)


@pytest.fixture()
def probe():
    from ATRI.configs import plugin_config

    service = "__audit_probe__"
    cfg = _cfg(service, auto_save=True)
    path = cfg.path
    try:
        yield cfg, path
    finally:
        plugin_config.pop(service, None)
        path.unlink(missing_ok=True)


def test_chat_entry_only_requires_think(monkeypatch):
    """缺聊天模型只降级，不拒绝整轮聊天；缺思考模型才拒绝。"""
    from ATRI.system.agent.agent import model_health

    def fake_health(think_ok=True, chat_ok=True):
        return [
            model_health.TypeHealth(
                slot="think",
                label="思考",
                group=model_health.GROUP_DIALOG,
                required=True,
                registered=["m"] if think_ok else [],
                preferred="",
                ok=think_ok,
                reason="" if think_ok else "未注册",
            ),
            model_health.TypeHealth(
                slot="chat",
                label="聊天",
                group=model_health.GROUP_DIALOG,
                required=False,
                registered=["m"] if chat_ok else [],
                preferred="",
                ok=chat_ok,
                reason="" if chat_ok else "未注册",
            ),
        ]

    assert model_health.can_think(fake_health(think_ok=True, chat_ok=False)) is True
    assert model_health.can_chat(fake_health(think_ok=True, chat_ok=False)) is False
    assert model_health.can_think(fake_health(think_ok=False, chat_ok=True)) is False


def test_required_specs_match_entry_gate():
    """health 的 required 必须与聊天入口一致：只有思考使用点必填。"""
    from ATRI.system.agent.agent.model_health import TYPE_SPECS

    required = {spec.slot for spec in TYPE_SPECS if spec.required}
    assert required == {"think"}


def test_parallel_render_config_defaults_off(probe):
    cfg, _ = probe
    assert cfg.get("chat_parallel_render") is False
    assert cfg.get("max_parallel_render") == 2


def test_outbox_batches_when_parallel_render_enabled(monkeypatch):
    """并行渲染只影响「取几条一起渲染」，发送仍按入队顺序。"""
    import asyncio

    from ATRI.system.agent.agent.outbox import ChatOutbox, ReplyJob
    from ATRI.system.agent.brain import chat_model

    sender_payloads: list[str] = []

    class Sender:
        mtype = 1

        async def send(self, message):
            sender_payloads.append(str(message))
            self.count = getattr(self, "count", 0) + 1

    class History:
        def add_response(self, text):
            pass

    from ATRI.system.agent.agent.function_calling import FunctionCallingData

    data = FunctionCallingData(
        sender_id="", chat_id="", sender=Sender(), data={}, current_history=History()
    )

    async def fake_call(model_type, prompt, event="Agent"):
        class R:
            pass

        resp = R()
        resp.content = f'{{"messages": ["{prompt.splitlines()[-4][-1]}"]}}'
        return resp

    monkeypatch.setattr(chat_model.llm_manager, "has_slot", lambda *_: True)
    monkeypatch.setattr(chat_model.llm_manager, "call_agent", fake_call)

    async def main():
        outbox = ChatOutbox(parallel_render=True, max_parallel_render=2)
        for i in range(3):
            await outbox.submit(
                ReplyJob(kind="text", intent=f"第{i}句", name="say", data=data)
            )
        await outbox.drain()
        return outbox

    asyncio.run(main())
    assert len(sender_payloads) == 3
