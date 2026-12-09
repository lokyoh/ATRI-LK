"""TokenRegistry（吊销登记簿）与 LoginRateLimiter（登录限速）的回归用例。

两个类都是零框架依赖的纯逻辑，可直接构造实例测试；
鉴权接线（verify_token / authentication）依赖 conf 与 nonebot 环境，不在本文件覆盖。

类通过 fixture 延迟导入：conftest 的 session fixture load_atri() 要先跑，
ATRI.system.webapi 包链（require("plugin_store") 等）在收集期还不可导入。
"""

from pathlib import Path

import pytest


@pytest.fixture
def token_registry_cls():
    from ATRI.system.webapi.security import TokenRegistry

    return TokenRegistry


@pytest.fixture
def login_rate_limiter_cls():
    from ATRI.system.webapi.security import LoginRateLimiter

    return LoginRateLimiter


class TestTokenRegistry:
    def test_register_and_contains(self, token_registry_cls, tmp_path: Path):
        registry = token_registry_cls(tmp_path / "token.json", load=False)
        registry.register("a")
        registry.register("b")
        assert registry.contains("a")
        assert registry.contains("b")

    def test_limit_evicts_oldest(self, token_registry_cls, tmp_path: Path):
        registry = token_registry_cls(tmp_path / "token.json", limit=3, load=False)
        for token in ("a", "b", "c", "d", "e"):
            registry.register(token)
        # 超出上限时最旧的被淘汰
        assert not registry.contains("a")
        assert not registry.contains("b")
        assert registry.contains("c")
        assert registry.contains("d")
        assert registry.contains("e")
        assert len(registry.tokens) == 3

    def test_revoke_removes_only_target(self, token_registry_cls, tmp_path: Path):
        registry = token_registry_cls(tmp_path / "token.json", load=False)
        registry.register("a")
        registry.register("b")
        registry.revoke("a")
        assert not registry.contains("a")
        assert registry.contains("b")
        # 重复吊销不报错
        registry.revoke("a")

    def test_persist_and_reload(self, token_registry_cls, tmp_path: Path):
        path = tmp_path / "token.json"
        registry = token_registry_cls(path, limit=5, load=False)
        registry.register("t1")
        registry.register("t2")

        # 新实例从文件恢复，吊销状态跨进程有效
        reloaded = token_registry_cls(path, limit=5)
        assert reloaded.contains("t1")
        assert reloaded.contains("t2")

        reloaded.revoke("t1")
        assert not token_registry_cls(path).contains("t1")
        assert token_registry_cls(path).contains("t2")

    def test_corrupt_file_tolerated(self, token_registry_cls, tmp_path: Path):
        path = tmp_path / "token.json"
        path.write_text("not-json{", encoding="utf8")
        # 坏文件不抛异常，等效于空名单
        registry = token_registry_cls(path)
        assert registry.tokens == []

    def test_non_string_entries_filtered(self, token_registry_cls, tmp_path: Path):
        path = tmp_path / "token.json"
        path.write_text('{"token": ["ok", 123, null]}', encoding="utf8")
        registry = token_registry_cls(path)
        assert registry.tokens == ["ok"]


class TestLoginRateLimiter:
    def test_failure_below_threshold_not_locked(self, login_rate_limiter_cls):
        limiter = login_rate_limiter_cls(max_failures=5, lock_duration=600)
        for _ in range(4):
            limiter.record_failure("1.2.3.4")
        assert not limiter.is_locked("1.2.3.4")

    def test_failures_reaching_threshold_locks(self, login_rate_limiter_cls):
        limiter = login_rate_limiter_cls(max_failures=5, lock_duration=600)
        for _ in range(5):
            limiter.record_failure("1.2.3.4")
        assert limiter.is_locked("1.2.3.4")

    def test_sliding_window_forgets_old_failures(self, login_rate_limiter_cls):
        now = 1000.0
        clock = lambda: now  # noqa: E731
        limiter = login_rate_limiter_cls(
            window=60, max_failures=5, lock_duration=600, clock=clock
        )
        for _ in range(4):
            limiter.record_failure("1.2.3.4")
        # 窗口外的旧失败不计入
        now += 120
        limiter.record_failure("1.2.3.4")
        assert not limiter.is_locked("1.2.3.4")

    def test_lock_expires(self, login_rate_limiter_cls):
        now = 1000.0
        clock = lambda: now  # noqa: E731
        limiter = login_rate_limiter_cls(
            window=60, max_failures=5, lock_duration=600, clock=clock
        )
        for _ in range(5):
            limiter.record_failure("1.2.3.4")
        assert limiter.is_locked("1.2.3.4")
        # 封禁到期自动解锁，且失败计数清零
        now += 601
        assert not limiter.is_locked("1.2.3.4")
        for _ in range(4):
            limiter.record_failure("1.2.3.4")
        assert not limiter.is_locked("1.2.3.4")

    def test_success_clears_failures(self, login_rate_limiter_cls):
        limiter = login_rate_limiter_cls(max_failures=5, lock_duration=600)
        for _ in range(4):
            limiter.record_failure("1.2.3.4")
        limiter.record_success("1.2.3.4")
        # 清零后重新计数
        limiter.record_failure("1.2.3.4")
        assert not limiter.is_locked("1.2.3.4")

    def test_ips_isolated(self, login_rate_limiter_cls):
        limiter = login_rate_limiter_cls(max_failures=5, lock_duration=600)
        for _ in range(5):
            limiter.record_failure("1.1.1.1")
        assert limiter.is_locked("1.1.1.1")
        assert not limiter.is_locked("2.2.2.2")
