import re
import time

from ATRI.utils.datetime import fromtimestamp
from ATRI.utils.model import BaseModel
from ATRI.utils.sqlite import DataBase

#: v1 新增的归因列。旧库按需补列，新库直接建全。
_TOKEN_COLUMNS_V1: tuple[tuple[str, str], ...] = (
    ("chat_id", "TEXT NOT NULL DEFAULT ''"),
    ("user_id", "TEXT NOT NULL DEFAULT ''"),
    ("slot", "TEXT NOT NULL DEFAULT ''"),
    ("estimated", "INTEGER NOT NULL DEFAULT 0"),
)

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _migrate_tokens(connection, old_version: int, table_name: str) -> None:
    """``tokens`` 表 0 → 1：补归因列，幂等且整批回滚。"""
    if old_version >= 1:
        return
    if not _IDENT_RE.fullmatch(table_name):
        raise ValueError(f"非法的表名：{table_name!r}")
    with connection:
        existing = {
            str(row[1])
            for row in connection.execute(f'PRAGMA table_info("{table_name}")')
        }
        for column, ddl in _TOKEN_COLUMNS_V1:
            if column not in existing:
                connection.execute(
                    f'ALTER TABLE "{table_name}" ADD COLUMN "{column}" {ddl}'
                )


class TokenUsage(BaseModel):
    prompt_tokens: int
    output_tokens: int
    cache_hit_tokens: int

    def __str__(self):
        return f"输入={self.prompt_tokens}, 输出={self.output_tokens}, 缓存命中={self.cache_hit_tokens}"


class TokenUsageData(BaseModel):
    name: str
    event: str
    usage: TokenUsage
    time: str
    """记录时间格式:yyyy年mm月dd日 hh:mm:ss"""
    chat_id: str = ""
    user_id: str = ""
    slot: str = ""
    estimated: bool = False
    """没有供应商用量、由本地估算（embedding / TTS）"""


class ModelTokenUsageManager:
    def __init__(self, db_name: str = "agent.db", tb_name: str = "tokens"):
        self._db_name = db_name
        self._tb_name = tb_name
        #: 懒加载：模块 import 时不要碰数据库，否则测试收集阶段就会对
        #: 真实的 data/sql/agent.db 执行迁移。
        self._db: DataBase | None = None
        self._table = None

    def _get_table(self):
        if self._table is None:
            table_content = (
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " model_name TEXT NOT NULL,"
                " event TEXT NOT NULL,"
                " prompt_tokens INT NOT NULL,"
                " output_tokens INT NOT NULL,"
                " cache_hit_tokens INT NOT NULL,"
                " created_at REAL NOT NULL,"
                " chat_id TEXT NOT NULL DEFAULT '',"
                " user_id TEXT NOT NULL DEFAULT '',"
                " slot TEXT NOT NULL DEFAULT '',"
                " estimated INTEGER NOT NULL DEFAULT 0"
            )
            self._db = DataBase(self._db_name)
            self._table = self._db.get_table(
                self._tb_name,
                table_content,
                1,
                lambda connection, version: _migrate_tokens(
                    connection, version, self._tb_name
                ),
            )
        return self._table

    def add_usage(
        self,
        model_name: str,
        event: str,
        usage: TokenUsage | dict,
        *,
        chat_id: str = "",
        user_id: str = "",
        slot: str = "",
        estimated: bool = False,
    ):
        if isinstance(usage, dict):
            usage_obj = TokenUsage.model_validate(usage)
        else:
            usage_obj = usage

        self._get_table().insert(
            {
                "model_name": model_name,
                "event": event,
                "prompt_tokens": int(usage_obj.prompt_tokens),
                "output_tokens": int(usage_obj.output_tokens),
                "cache_hit_tokens": int(usage_obj.cache_hit_tokens),
                "created_at": time.time(),
                "chat_id": str(chat_id or ""),
                "user_id": str(user_id or ""),
                "slot": str(slot or ""),
                "estimated": 1 if estimated else 0,
            }
        )

    @staticmethod
    def _to_usage_data(row) -> TokenUsageData:
        (
            model_name,
            event,
            prompt_tokens,
            output_tokens,
            cache_hit_tokens,
            created_at,
            chat_id,
            user_id,
            slot,
            estimated,
        ) = row
        return TokenUsageData(
            name=model_name,
            event=event,
            usage=TokenUsage(
                prompt_tokens=int(prompt_tokens),
                output_tokens=int(output_tokens),
                cache_hit_tokens=int(cache_hit_tokens),
            ),
            time=fromtimestamp(float(created_at)).strftime("%Y年%m月%d日 %H:%M:%S"),
            chat_id=str(chat_id or ""),
            user_id=str(user_id or ""),
            slot=str(slot or ""),
            estimated=bool(estimated),
        )

    def get_all_usage(self) -> dict[str, list[TokenUsageData]]:
        rows = self._get_table().select_all(
            "model_name, event, prompt_tokens, output_tokens, cache_hit_tokens,"
            " created_at, chat_id, user_id, slot, estimated"
        )
        result: dict[str, list[TokenUsageData]] = {}
        for row in rows:
            usage_data = self._to_usage_data(row)
            result.setdefault(usage_data.name, []).append(usage_data)
        return result

    def get_usage(self, model_name: str) -> list[TokenUsageData]:
        rows = self._get_table().select(
            "model_name, event, prompt_tokens, output_tokens, cache_hit_tokens,"
            " created_at, chat_id, user_id, slot, estimated",
            {"model_name": model_name},
        )
        return [self._to_usage_data(row) for row in rows]

    def delete_usage_between(self, start_timestamp: float, end_timestamp: float) -> int:
        return self._get_table().delete(
            f"created_at >= {start_timestamp} AND created_at < {end_timestamp}"
        )


MTYM = ModelTokenUsageManager()
