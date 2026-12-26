from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from ATRI.configs.plugin_config import ConfigValidationError
from ATRI.exceptions import ServiceNotFoundError, str_traceback
from ATRI.log import log

from .base_model import Result


def _envelope(status: int, info: str) -> JSONResponse:
    body = jsonable_encoder(Result.fail(info, code=status))
    # 前端非 2xx 只读 data.detail，信封里补一份，免得只弹「服务器被吃了」
    body["detail"] = info
    return JSONResponse(status_code=status, content=body)


async def handle_config_validation(
    request: Request, exc: ConfigValidationError
) -> JSONResponse:
    # 422 而非 400：400 留给参数/请求语义错误，422 表示配置校验未通过
    return _envelope(422, "；".join(exc.errors) or "配置校验失败")


async def handle_service_not_found(
    request: Request, exc: ServiceNotFoundError
) -> JSONResponse:
    return _envelope(404, str(exc) or "找不到指定对象")


async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    log.error(f"{request.method} {request.url.path} 未处理异常: {str_traceback(exc)}")
    return _envelope(500, "服务器内部错误")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ConfigValidationError, handle_config_validation)
    app.add_exception_handler(ServiceNotFoundError, handle_service_not_found)
    app.add_exception_handler(Exception, handle_unexpected)
