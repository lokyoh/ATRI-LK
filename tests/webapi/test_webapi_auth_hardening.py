"""WebAPI 安全接线的回归。

* ``/configure/restart`` 曾是唯一没挂鉴权的写端点，任何人 curl 一下就能重启进程；
* ``verify_token`` 在 ``try`` 之外调 ``_strip_scheme``，首帧传非字符串直接抛异常。

导入全部放在 fixture 里：``ATRI.system.webapi`` 包链要等 conftest 的
``load_atri()`` 跑完才可导入（另有 ``require("plugin_store")``）。
"""

from __future__ import annotations

import pytest


@pytest.fixture
def security():
    import ATRI.system.webapi.security as module

    return module


class TestStripScheme:
    def test_plain_token(self, security):
        assert security._strip_scheme("abc") == "abc"

    def test_bearer_prefix_any_case(self, security):
        for raw in ("Bearer abc", "bearer abc", "BEARER abc"):
            assert security._strip_scheme(raw) == "abc"

    def test_non_string_does_not_raise(self, security):
        """WS 首帧的 token 来自 json，可能是数字/对象/None。"""
        for bad in (None, 123, {"a": 1}, ["x"], b"bytes"):
            assert security._strip_scheme(bad) == ""


class TestVerifyTokenTypeSafety:
    def test_non_string_returns_none(self, security):
        for bad in (None, 123, {"a": 1}, ["x"]):
            assert security.verify_token(bad) is None

    def test_empty_returns_none(self, security):
        assert security.verify_token("") is None

    def test_garbage_returns_none(self, security):
        assert security.verify_token("not-a-jwt") is None
        assert security.verify_token("Bearer not-a-jwt") is None


class TestAuthFailureStatus:
    def test_invalid_token_returns_401(self, security):
        """B3：登录失效必须是 401，前端据此清凭证并跳登录页。"""
        from fastapi import HTTPException, Response

        dependency = security.authentication()
        inner = dependency.dependency
        with pytest.raises(HTTPException) as exc:
            inner(Response(), token="not-a-valid-token")
        assert exc.value.status_code == 401


class TestRestartNeedsAuth:
    def test_restart_route_has_auth_dependency(self):
        from fastapi.routing import APIRoute

        from ATRI.system.webapi.api.configure import router

        restart = next(
            route
            for route in router.routes
            if isinstance(route, APIRoute) and route.path.endswith("/restart")
        )
        assert restart.dependant.dependencies, "restart 必须挂 authentication()"


class TestLogNameWhitelist:
    def _valid(self, name: str) -> bool:
        from ATRI.system.webapi.api.logs.history import _valid_log_name

        return _valid_log_name(name)

    def test_rotated_log_name_accepted(self):
        # loguru rotation 的实际命名
        assert self._valid("20261125-23.2026-11-25_23-28-10_756995.log")
        assert self._valid("20261125-23.log")

    def test_traversal_rejected(self):
        for bad in ("../etc/passwd", "a/b.log", "..", "x.txt", "..\\x.log"):
            assert not self._valid(bad), bad

    def test_pattern_is_single_segment(self):
        """白名单必须只吃单层文件名：任何分隔符都不该匹配。"""
        for bad in ("a/b.log", "a\\b.log", "x/../y.log"):
            assert not self._valid(bad), bad
