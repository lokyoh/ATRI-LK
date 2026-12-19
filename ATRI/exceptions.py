import time
import traceback
from pathlib import Path

from ATRI.log import log
from ATRI.utils import gen_random_str
from ATRI.utils.model import BaseModel

ERROR_DIR = Path(".") / "data" / "errors"
ERROR_DIR.mkdir(parents=True, exist_ok=True)


class ErrorInfo(BaseModel):
    track_id: str
    prompt: str
    time: str
    content: str


def save_error(prompt: str, content: str) -> str:
    track_id = gen_random_str(8)
    data = ErrorInfo(
        track_id=track_id,
        prompt=prompt,
        time=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        content=content,
    )
    path = ERROR_DIR / f"{track_id}.json"
    data.write_into_file(path)
    return track_id


def load_error(track_id: str) -> ErrorInfo:
    path = ERROR_DIR / f"{track_id}.json"
    return ErrorInfo.read_from_file(path)


def list_errors(limit: int = 20) -> list[ErrorInfo]:
    """按修改时间倒序列出最近的错误记录，坏文件直接跳过。"""
    if limit <= 0:
        return []
    files = sorted(
        ERROR_DIR.glob("*.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    result: list[ErrorInfo] = []
    for path in files:
        try:
            result.append(ErrorInfo.read_from_file(path))
        except Exception:
            continue
        if len(result) >= limit:
            break
    return result


def cleanup_errors(keep_days: int = 30) -> int:
    """删除超过保留期的错误文件，返回删除数量。"""
    if keep_days <= 0:
        return 0
    cutoff = time.time() - keep_days * 86400
    removed = 0
    for path in ERROR_DIR.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


class BaseBotException(Exception):  # noqa: N818
    prompt: str | None = "ignore"

    def __init__(self, prompt: str | None) -> None:
        self.prompt = prompt or self.__class__.prompt or self.__class__.__name__
        super().__init__(self.prompt)


class NotConfigured(BaseBotException):
    prompt = "缺少配置"


class InvalidConfigured(BaseBotException):
    prompt = "无效配置"


class WriteFileError(BaseBotException):
    prompt = "写入错误"


class ReadFileError(BaseBotException):
    prompt = "读取文件失败"


class RequestError(BaseBotException):
    prompt = "网页/接口请求错误"


class FormatError(BaseBotException):
    prompt = "格式错误"


class ServiceRegisterError(BaseBotException):
    prompt = "服务注册错误"


class ServiceNotFoundError(BaseBotException):
    prompt = "找不到指定服务"


class PluginError(BaseBotException):
    prompt = "插件错误"


class BotRuntimeError(BaseBotException):
    prompt = "机器人运行时错误"


class DatabaseMigrationError(BotRuntimeError):
    prompt = "数据库迁移失败"


class EventRuntimeError(BaseBotException):
    prompt = "事件运行错误"

    def __init__(self, prompt: str, content: str) -> None:
        self.content = content
        super().__init__(prompt)


def str_traceback(e) -> str:
    """
    获取错误的精简追踪信息。
    :param e: 错误对象
    :return: 精简后的错误信息文本
    """
    return _str_traceback(traceback.format_exception(type(e), e, e.__traceback__))


def _str_traceback(traceback_msg: list) -> str:
    filtered_lines = [traceback_msg[0]]
    for line in traceback_msg[1:-1]:
        if "site-packages" not in line:
            filtered_lines.append(line)
    filtered_lines.append(traceback_msg[-1])
    return "".join(filtered_lines)


def friendly_error(
    exc: BaseException,
    action: str,
    *,
    hint: str | None = None,
) -> str:
    """把异常翻成给用户看的一句话，原文只写日志。

    群聊里直出 ``f"{exc}"`` 可能带路径、SQL、内部类名，甚至暴露调用栈。统一走
    这里：业务代码手写的提示（``BaseBotException`` / ``ValueError``）照常展示，
    其余异常只给「{action}失败」加一个追踪号，细节进日志与 ``data/errors``，
    管理员可用 ``/追踪 <ID>`` 查回。

    :param exc: 捕获到的异常
    :param action: 动作名，如「保存图片」，结果拼成「❌ 保存图片失败：…」
    :param hint: 补充的下一步提示，如「请稍后重试」
    :return: 可直接发送给用户的消息
    """
    if isinstance(exc, BaseBotException):
        log.debug(f"{action}失败：{exc.prompt}")
        detail = exc.prompt
        tracked = ""
    elif isinstance(exc, ValueError) and str(exc).strip():
        # 这类异常由业务代码手写（"体力不足"、"商品不存在"），本身就是人话。
        log.debug(f"{action}失败：{exc}")
        detail = str(exc).strip()
        tracked = ""
    else:
        log.error(f"{action}失败：{str_traceback(exc)}")
        detail = "内部错误"
        track_id = save_error(action, str_traceback(exc))
        tracked = f"（追踪号 {track_id}）"
        if hint is None:
            hint = "请稍后重试；若持续失败，把追踪号交给维护者查看"
    text = f"❌ {action}失败：{detail}{tracked}"
    if hint:
        text += f"\n{hint}"
    return text
