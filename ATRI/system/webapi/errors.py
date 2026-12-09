from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from ATRI.configs.plugin_config import ConfigValidationError
from ATRI.exceptions import ServiceNotFoundError, str_traceback
from ATRI.log import log

from .base_model import Result


def _envelope(status: int, info: str) -> JSONResponse:
    body = Result.fail(info, code=status)
    return JSONResponse(status_code=status, content=jsonable_encoder(body))


async def handle_config_validation(
    request: Request, exc: ConfigValidationError
) -> JSONResponse:
    return _envelope(400, "；".join(exc.errors) or "配置校验失败")


async def handle_service_not_found(
    request: Request, exc: ServiceNotFoundError
) -> JSONResponse:
    return _envelope(404, str(exc) or "找不到指定对象")


async def handle_lookup(request: Request, exc: LookupError) -> JSONResponse:
    # KeyError 是 LookupError 的子类，但它通常是代码 bug，不该伪装成 404
    if isinstance(exc, KeyError):
        return await handle_unexpected(request, exc)
    return _envelope(404, str(exc) or "找不到指定对象")


async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    log.error(f"{request.method} {request.url.path} 未处理异常: {str_traceback(exc)}")
    return _envelope(500, "服务器内部错误")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ConfigValidationError, handle_config_validation)
    app.add_exception_handler(ServiceNotFoundError, handle_service_not_found)
    app.add_exception_handler(LookupError, handle_lookup)
    app.add_exception_handler(Exception, handle_unexpected)
