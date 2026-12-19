from datetime import datetime
from typing import Any, TypeVar

from nonebot.compat import PYDANTIC_V2
from pydantic import BaseModel

T = TypeVar("T")

RT = TypeVar("RT")

if PYDANTIC_V2:
    from pydantic import field_validator as validator_decorator
else:
    from pydantic import validator as validator_decorator


class User(BaseModel):
    username: str
    password: str


class Token(BaseModel):
    access_token: str
    token_type: str


class Result[RT](BaseModel):
    """
    总体返回
    """

    suc: bool
    """调用状态"""
    code: int = 200
    """code"""
    info: str = "操作成功"
    """info"""
    warning: str | None = None
    """警告信息"""
    data: RT | None = None
    """返回数据"""

    @classmethod
    def warning_(cls, info: str, code: int = 200) -> "Result[RT]":
        return cls(suc=True, warning=info, code=code)

    @classmethod
    def fail(cls, info: str = "异常错误", code: int = 500) -> "Result[RT]":
        return cls(suc=False, info=info, code=code)

    @classmethod
    def ok(
        cls, data: Any = None, info: str = "操作成功", code: int = 200
    ) -> "Result[RT]":
        return cls(suc=True, info=info, code=code, data=data)


class QueryModel[T](BaseModel):
    """
    基本查询条件
    """

    index: int
    """页数"""
    size: int
    """每页数量"""
    data: T | None = None
    """携带数据"""

    @validator_decorator("index")
    def index_validator(cls, index):  # noqa: N805
        if index < 1:
            raise ValueError("查询下标小于1...")
        return index

    @validator_decorator("size")
    def size_validator(cls, size):  # noqa: N805
        if size < 1:
            raise ValueError("每页数量小于1...")
        return size


class BaseResultModel(BaseModel):
    """
    基础返回
    """

    total: int
    """总页数"""
    data: Any
    """数据"""


MAX_PAGE_SIZE = 500
"""单页上限，与 lkbot 用户列表的默认上限一致，防止一次拉空内存表。"""


def normalize_page(index: int | None, size: int | None) -> tuple[int, int] | None:
    """校验并归一化 ``index`` / ``size`` 分页参数。

    两者都为 ``None`` 时返回 ``None``（调用方保持原有整表返回行为），
    否则缺省为第 1 页 / 每页 20 条。
    """
    if index is None and size is None:
        return None
    page = 1 if index is None else int(index)
    per_page = 20 if size is None else int(size)
    if page < 1:
        raise ValueError("页码 index 不能小于 1")
    if per_page < 1:
        raise ValueError("每页数量 size 不能小于 1")
    if per_page > MAX_PAGE_SIZE:
        raise ValueError(f"每页数量 size 不能超过 {MAX_PAGE_SIZE}")
    return page, per_page


def paginate(items: Any, index: int | None, size: int | None) -> Any:
    """无分页参数时原样返回列表；带参数时返回统一分页结构。

    结构与记忆浏览页保持一致：``{total, index, size, items}``。
    """
    spec = normalize_page(index, size)
    if spec is None:
        return items
    page, per_page = spec
    data = list(items)
    start = (page - 1) * per_page
    return {
        "total": len(data),
        "index": page,
        "size": per_page,
        "items": data[start : start + per_page],
    }


class SystemStatus(BaseModel):
    """
    系统状态
    """

    cpu: float
    memory: float
    disk: float
    check_time: datetime


class SystemFolderSize(BaseModel):
    """
    资源文件占比
    """

    name: str
    """名称"""
    size: float
    """大小"""
    full_path: str | None
    """完整路径"""
    is_dir: bool
    """是否为文件夹"""
