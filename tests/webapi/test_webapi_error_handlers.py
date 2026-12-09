"""WebAPI 统一异常出口。

存量端点的 200 + 业务 code 是正常返回，不受影响；这里只覆盖「异常冒出来」的情况。
"""

from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException
from starlette.requests import Request


def _request(path: str = "/atri/api/x") -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "root_path": "",
    }
    return Request(scope)


def _errors():
    import ATRI.system.webapi.errors as module

    return module


def _body(response) -> dict:
    return json.loads(response.body)


class TestRegistration:
    def test_all_handlers_installed(self):
        from ATRI.configs.plugin_config import ConfigValidationError
        from ATRI.exceptions import ServiceNotFoundError

        app = FastAPI()
        _errors().install_error_handlers(app)

        assert app.exception_handlers[ConfigValidationError]
        assert app.exception_handlers[ServiceNotFoundError]
        assert app.exception_handlers[LookupError]
        assert app.exception_handlers[Exception]

    def test_http_exception_left_alone(self):
        """401/403 仍由 FastAPI 自己的 handler 出，不能被改成业务信封。"""
        app = FastAPI()
        _errors().install_error_handlers(app)

        assert HTTPException not in app.exception_handlers

    def test_installs_on_real_app(self):
        """真 app（nonebot.get_app()）上也能装，重复装不报错。"""
        import nonebot

        from ATRI.configs.plugin_config import ConfigValidationError

        app = nonebot.get_app()
        _errors().install_error_handlers(app)
        _errors().install_error_handlers(app)

        assert callable(app.exception_handlers[ConfigValidationError])


class TestDispatch:
    """真的走一遍 Starlette 的分发，确认 handler 会被挑中。"""

    def test_config_validation_400_through_app(self):
        from fastapi.testclient import TestClient

        from ATRI.configs.plugin_config import ConfigValidationError

        app = FastAPI()
        _errors().install_error_handlers(app)

        @app.get("/boom")
        async def boom():
            raise ConfigValidationError(["坏配置"])

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/boom")

        assert response.status_code == 400
        assert response.json() == {
            "suc": False,
            "code": 400,
            "info": "坏配置",
            "warning": None,
            "data": None,
        }

    def test_unexpected_500_through_app(self):
        from fastapi.testclient import TestClient

        app = FastAPI()
        _errors().install_error_handlers(app)

        @app.get("/boom")
        async def boom():
            raise RuntimeError("炸了")

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/boom")

        assert response.status_code == 500
        assert response.json()["info"] == "服务器内部错误"

    def test_index_error_404_through_app(self):
        from fastapi.testclient import TestClient

        app = FastAPI()
        _errors().install_error_handlers(app)

        @app.get("/boom")
        async def boom():
            raise IndexError("越界")

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/boom")

        assert response.status_code == 404
        assert response.json()["code"] == 404


class TestHandlers:
    async def test_config_validation_is_400(self):
        from ATRI.configs.plugin_config import ConfigValidationError

        exc = ConfigValidationError(["端口必须是整数", "时区不存在"])
        response = await _errors().handle_config_validation(_request(), exc)

        body = _body(response)
        assert response.status_code == 400
        assert body["suc"] is False
        assert body["code"] == 400
        assert "端口必须是整数" in body["info"]
        assert "时区不存在" in body["info"]

    async def test_service_not_found_is_404(self):
        from ATRI.exceptions import ServiceNotFoundError

        response = await _errors().handle_service_not_found(
            _request(), ServiceNotFoundError("没有这个服务")
        )

        body = _body(response)
        assert response.status_code == 404
        assert body["code"] == 404
        assert "没有这个服务" in body["info"]

    async def test_index_error_is_404(self):
        response = await _errors().handle_lookup(_request(), IndexError("下标越界"))

        assert response.status_code == 404
        assert "下标越界" in _body(response)["info"]

    async def test_key_error_stays_500(self):
        """KeyError 也是 LookupError，但那是 bug，不该被当成 404。"""
        response = await _errors().handle_lookup(_request(), KeyError("boom"))

        assert response.status_code == 500
        assert _body(response)["code"] == 500

    async def test_unexpected_is_500(self):
        response = await _errors().handle_unexpected(_request(), ValueError("炸了"))

        body = _body(response)
        assert response.status_code == 500
        assert body == {
            "suc": False,
            "code": 500,
            "info": "服务器内部错误",
            "warning": None,
            "data": None,
        }
