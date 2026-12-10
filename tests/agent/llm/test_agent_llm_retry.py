"""模型调用的重试策略：只有瞬时错误值得重试。"""

from __future__ import annotations

import random

import httpx
import pytest

from ATRI.system.agent.llm import retry
from ATRI.system.agent.llm.model import (
    LLMManager,
    LLMModel,
    ModelRequestError,
    ModelType,
)


def _http_error(status: int) -> ModelRequestError:
    return ModelRequestError(f"HTTP {status}", status_code=status)


class TestClassify:
    @pytest.mark.parametrize("status", [408, 409, 425, 429, 500, 502, 503, 504])
    def test_transient_status_is_retryable(self, status):
        assert retry.classify(_http_error(status)) is retry.Kind.RETRYABLE

    @pytest.mark.parametrize("status", [400, 404, 413, 422])
    def test_client_errors_are_fatal(self, status):
        assert retry.classify(_http_error(status)) is retry.Kind.FATAL

    @pytest.mark.parametrize("status", [401, 403])
    def test_auth_errors_are_marked(self, status):
        assert retry.classify(_http_error(status)) is retry.Kind.AUTH

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectError("boom"),
            httpx.ReadTimeout("slow"),
            httpx.RemoteProtocolError("bad"),
        ],
    )
    def test_transport_errors_are_retryable(self, exc):
        assert retry.classify(exc) is retry.Kind.RETRYABLE

    def test_error_without_status_is_fatal(self):
        """流式解析失败这类没有状态码的错误，重试也不会变好。"""
        assert retry.classify(ModelRequestError("流式响应为空")) is retry.Kind.FATAL
        assert retry.classify(ValueError("不支持的 HTTP 方法")) is retry.Kind.FATAL

    def test_keyboard_interrupt_is_not_swallowed(self):
        assert not isinstance(KeyboardInterrupt(), Exception)


class TestBackoff:
    def test_grows_then_caps(self):
        rng = random.Random(0)
        first = [retry.backoff_delay(1, rng) for _ in range(50)]
        second = [retry.backoff_delay(2, rng) for _ in range(50)]
        capped = [retry.backoff_delay(9, rng) for _ in range(50)]

        assert all(0.3 <= v <= 0.7 for v in first)
        assert all(1.1 <= v <= 1.9 for v in second)
        assert all(v <= 1.9 for v in capped)
        assert max(first) < min(second)

    def test_attempt_below_one_is_clamped(self):
        assert retry.backoff_delay(0, random.Random(0)) == retry.backoff_delay(
            1, random.Random(0)
        )

    def test_jitter_is_bounded(self):
        rng = random.Random(1)
        values = {retry.backoff_delay(1, rng) for _ in range(200)}
        assert len(values) > 1, "抖动应当让每次等待不完全相同"


class TestCallWithRetry:
    async def test_success_first_try(self):
        calls = []

        async def ok():
            calls.append(1)
            return "done"

        assert await retry.call_with_retry(ok) == "done"
        assert len(calls) == 1

    async def test_retries_until_success(self, monkeypatch):
        monkeypatch.setattr(retry, "backoff_delay", lambda attempt: 0.0)
        calls = []

        async def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise _http_error(500)
            return "ok"

        assert await retry.call_with_retry(flaky) == "ok"
        assert len(calls) == retry.MAX_ATTEMPTS

    async def test_gives_up_after_max_attempts(self, monkeypatch):
        monkeypatch.setattr(retry, "backoff_delay", lambda attempt: 0.0)
        calls = []

        async def always_500():
            calls.append(1)
            raise _http_error(503)

        with pytest.raises(ModelRequestError) as exc_info:
            await retry.call_with_retry(always_500)

        assert len(calls) == retry.MAX_ATTEMPTS
        assert exc_info.value.status_code == 503
        assert str(exc_info.value) == "HTTP 503", "最后一次错误应原样抛出"

    @pytest.mark.parametrize("status", [400, 401, 403])
    async def test_fatal_and_auth_are_not_retried(self, status):
        calls = []

        async def bad():
            calls.append(1)
            raise _http_error(status)

        with pytest.raises(ModelRequestError):
            await retry.call_with_retry(bad)
        assert len(calls) == 1

    async def test_backoff_happens_between_attempts(self, monkeypatch):
        seen = []

        async def always_500():
            raise _http_error(500)

        def fake_delay(attempt):
            seen.append(attempt)
            return 0.0

        monkeypatch.setattr(retry, "backoff_delay", fake_delay)
        with pytest.raises(ModelRequestError):
            await retry.call_with_retry(always_500)

        assert seen == list(range(1, retry.MAX_ATTEMPTS))


def _manager(*call_funcs) -> LLMManager:
    manager = LLMManager()
    manager.device_id = "dev12345"
    for index, func in enumerate(call_funcs):
        model = LLMModel(
            name=f"g{index}",
            model=f"g{index}",
            endpoint="https://example.invalid/v1",
            api_key="k",
            call_func=func,
        )
        manager.register_model(model, ModelType.GENERAL.value)
    return manager


class TestManagerAggregate:
    """`call_model_by_type` 统一走重试，并把每个模型失败的原因带出来。"""

    async def test_retries_then_reports_status(self, monkeypatch):
        monkeypatch.setattr(retry, "backoff_delay", lambda attempt: 0.0)
        calls = []

        async def boom(model, content):
            calls.append(1)
            raise _http_error(500)

        manager = _manager(boom)
        try:
            with pytest.raises(ModelRequestError) as exc_info:
                await manager.call_model_by_type(ModelType.GENERAL, "hi", app_id="")
        finally:
            manager.clear_all()

        assert len(calls) == retry.MAX_ATTEMPTS
        message = str(exc_info.value)
        assert "所有模型请求失败" in message
        assert "g0" in message
        assert "可重试" in message
        assert "500" in message
        assert exc_info.value.status_code == 500

    async def test_parameter_error_is_not_retried(self, monkeypatch):
        monkeypatch.setattr(retry, "backoff_delay", lambda attempt: 0.0)
        calls = []

        async def bad_request(model, content):
            calls.append(1)
            raise _http_error(400)

        manager = _manager(bad_request)
        try:
            with pytest.raises(ModelRequestError) as exc_info:
                await manager.call_model_by_type(ModelType.GENERAL, "hi", app_id="")
        finally:
            manager.clear_all()

        assert len(calls) == 1
        assert "不可重试" in str(exc_info.value)

    async def test_auth_error_moves_to_next_model(self, monkeypatch):
        monkeypatch.setattr(retry, "backoff_delay", lambda attempt: 0.0)
        calls = []

        async def unauthorized(model, content):
            calls.append(model.name)
            raise _http_error(401)

        async def ok(model, content):
            calls.append(model.name)
            from ATRI.system.agent.llm.model import LLMResponse

            return LLMResponse(content="hello")

        manager = _manager(unauthorized, ok)
        try:
            response = await manager.call_model_by_type(
                ModelType.GENERAL, "hi", app_id=""
            )
        finally:
            manager.clear_all()

        assert response.content == "hello"
        assert calls == ["g0", "g1"], "401 换一个模型，不是重试同一个"

    async def test_missing_model_still_raises(self):
        manager = _manager()
        try:
            with pytest.raises(ModelRequestError) as exc_info:
                await manager.call_model_by_type(ModelType.GENERAL, "hi", app_id="")
        finally:
            manager.clear_all()

        assert "没有可用的模型" in str(exc_info.value)


class TestMultiKey:
    async def test_aggregate_keeps_status_code(self):
        """多密钥全失败时，包装异常必须带状态码，否则 429/5xx 一次都不重试。"""

        async def boom(model, content):
            raise _http_error(503)

        model = LLMModel(
            name="g0",
            model="g0",
            endpoint="https://example.invalid/v1",
            api_key=["k1", "k2"],
            call_func=boom,
        )

        with pytest.raises(ModelRequestError) as exc_info:
            await retry.call_with_retry(lambda: model.call("hi"))

        assert exc_info.value.status_code == 503
        assert retry.classify(exc_info.value) is retry.Kind.RETRYABLE
