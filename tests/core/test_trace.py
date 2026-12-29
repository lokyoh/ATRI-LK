"""单条消息的 trace（S4）。

要求：同一个事件里鉴权、思考、发送共用同一个 ID；没有事件上下文时也能
单独用；埋点失败不能影响消息。
"""

import re

import pytest

from ATRI import trace


def test_new_generates_short_id_and_meta():
    recorder = trace.new(service="lkchat", chat_id="100000001")

    assert re.fullmatch(r"[0-9a-f]{12}", recorder.trace_id)
    assert recorder.service == "lkchat"
    assert recorder.meta == {"chat_id": "100000001"}
    assert recorder.duration_ms >= 0


def test_new_accepts_external_id():
    recorder = trace.new("scheduled", trace_id="fixed-id")

    assert recorder.trace_id == "fixed-id"


def test_from_state_reuses_recorder_and_takes_service():
    state = {}

    first = trace.from_state(state, service="lkchat")
    second = trace.from_state(state, service="other")

    assert first is second
    assert state[trace.STATE_KEY] is first
    # 第一个调用方已经声明了服务，后来的不覆盖。
    assert first.service == "lkchat"


def test_from_state_without_state_still_returns_recorder():
    recorder = trace.from_state(None, service="initiative")

    assert recorder.service == "initiative"
    assert trace.current() is None


def test_finish_state_pops_and_writes_once(monkeypatch):
    events = []
    from ATRI.system.agent.agent import telemetry as telemetry_mod

    monkeypatch.setattr(
        telemetry_mod.telemetry,
        "record",
        lambda event, **fields: events.append((event, fields)),
    )
    state = {}
    recorder = trace.from_state(state, service="lkchat")
    recorder.add_span("auth", 1.25, detail="allow")
    recorder.note("outbound", "banned_word", detail="命中")

    payload = trace.finish_state(state)

    assert trace.STATE_KEY not in state
    assert payload["trace_id"] == recorder.trace_id
    assert payload["service"] == "lkchat"
    assert payload["spans"][0]["name"] == "auth"
    assert payload["spans"][0]["duration_ms"] == 1.25
    assert payload["notes"] == [
        {"kind": "outbound", "action": "banned_word", "detail": "命中"}
    ]
    assert events == [("trace", payload)]

    # 事件结束再写一次：保留原汇总，不重复落盘。
    assert recorder.finish("again") == {}
    assert trace.finish_state(state) == {}


def test_span_records_failure_and_reraises():
    recorder = trace.new("test")

    with (
        pytest.raises(RuntimeError),
        recorder.span("thinking", detail="round=2"),
    ):
        raise RuntimeError("boom")

    span = recorder.spans[-1]
    assert span.name == "thinking"
    assert span.ok is False
    assert span.detail == "round=2"


def test_use_binds_and_restores_nested_recorders():
    outer = trace.new("outer")
    inner = trace.new("inner")

    assert trace.current() is None
    with trace.use(outer):
        assert trace.current() is outer
        assert trace.current_id() == outer.trace_id
        with trace.use(inner):
            assert trace.current_id() == inner.trace_id
        assert trace.current() is outer
    assert trace.current() is None


def test_use_none_is_a_noop():
    with trace.use(None) as recorder:
        assert recorder is None
    assert trace.current() is None


def test_telemetry_attaches_current_trace_id(monkeypatch, tmp_path):
    from ATRI.system.agent.agent import telemetry as telemetry_mod

    monkeypatch.setattr(telemetry_mod, "_telemetry_dir", lambda: tmp_path)
    # 采集默认关闭，且前面的用例可能已通过配置同步关掉单例；本用例只验证 trace_id 透传。
    monkeypatch.setattr(telemetry_mod.telemetry, "enabled", True)
    recorder = trace.new("test")
    recorder.trace_id = "trace-123"

    with trace.use(recorder):
        telemetry_mod.telemetry.record("tool", name="say", ok=True)

    # 没有绑定 trace 时，事件里不会凭空多出一个 ID。
    telemetry_mod.telemetry.record("tool", name="say", ok=True)

    lines = (tmp_path / next(p.name for p in tmp_path.glob("*.jsonl"))).read_text(
        encoding="utf-8"
    )
    first, second = [line for line in lines.splitlines() if line.strip()][:2]
    assert '"trace_id": "trace-123"' in first
    assert "trace_id" not in second


def test_finish_is_silent_when_telemetry_breaks(monkeypatch):
    from ATRI.system.agent.agent import telemetry as telemetry_mod

    def boom(*_args, **_kwargs):
        raise RuntimeError("磁盘满了")

    monkeypatch.setattr(telemetry_mod.telemetry, "record", boom)

    payload = trace.new("test").finish()

    assert payload["outcome"] == "ok"


def test_bind_and_unbind_return_to_previous():
    previous = trace.new("previous")
    recorder = trace.new("current")

    token = trace.bind(previous)
    try:
        token2 = trace.bind(recorder)
        assert trace.current() is recorder
        trace.unbind(token2)
        assert trace.current() is previous
    finally:
        trace.unbind(token)
    assert trace.current() is None


def test_note_is_capped():
    recorder = trace.new("test")

    for index in range(80):
        recorder.note("outbound", "step", detail=str(index))

    assert len(recorder.notes) == 50
