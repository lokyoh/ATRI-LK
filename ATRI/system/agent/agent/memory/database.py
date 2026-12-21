import json
import math
import re
import threading
import time
from array import array
from collections import OrderedDict
from typing import Any

from ATRI.log import log
from ATRI.utils.datetime import date_fromtimestamp
from ATRI.utils.sqlite import DataBase

#: numpy 只用来批量算余弦；缺了就用纯 Python 兜底，不因此让记忆不可用。
try:
    import numpy as np
except ImportError:  # pragma: no cover - 部署环境几乎都装了
    np = None  # type: ignore[assignment]

# Default values
DEFAULT_DECAY_RATE = 1e-7  # per-second exponential decay factor (very slow by default)

#: 衰减后的重要度下限。低于它只钳住、不删除——删除由显式整理动作负责。
#: 原先的实现会在重要度跌破 1e-6 时直接 delete，配合复利衰减会让一年前的
#: 记忆在几天内全部消失（见 docs/agent-memory-design.md §一.1）。
MIN_IMPORTANCE = 1e-3

#: 记忆主体：ATRI 自己。「记忆是 ATRI 的经历」——这一维不能省。
#: 存 metadata.subject；用户相关的记忆存解析后的主账号 ID。
SELF_SUBJECT = "self"

#: 换模型后旧向量与新向量不在同一语义空间，余弦值不可比——检索时据此排除。
EMBEDDING_MODEL_KEY = "embedding_model"

#: 旧数据把模型标识写在 metadata 里；启动时搬到 memory_vectors.model 并清掉。
_LEGACY_EMBEDDING_MODEL_KEY = EMBEDDING_MODEL_KEY

#: 词法兜底命中的固定基础分：不与余弦值直接比大小（两把尺子）。
LEXICAL_FALLBACK_SIMILARITY = 0.5

#: 记忆的情绪强度（-1.0 ~ 1.0）在 metadata 里的键名。
#: 与 importance 是两件事：importance 决定「值不值得记」，
#: emotion 决定「记得多牢、会不会被突然想起」。
EMOTION_KEY = "emotion"

#: 衰减游标：上次结算到哪个时刻。放 metadata 而不是 last_accessed——
#: last_accessed 表示「最近被想起」，由同一个字段兼做衰减基准时，每天的
#: 全表结算会把前者抹成同一个值，强化信号就消失了。
DECAY_CURSOR_KEY = "decay_cursor"

#: 已被归并聚合的原始记忆。它们不再参与检索（改由聚合后的少数几条代表），
#: 但仍留在库里，随时可查、可恢复。
CONSOLIDATED_KEY = "consolidated"

#: 失效时间戳。「明天要上学」过期后仍是「明天」，这类事实一旦不退出检索，
#: 她会说出明确错误的事——比记得少更糟。
VALID_UNTIL_KEY = "valid_until"

#: 过期宽限天数。过期当场就从检索里消失，但数据保留这几天再删——
#: 抓错的时效（模型把永久事实猜成有期限）在这个窗口里还能人工救回来。
EXPIRED_GRACE_DAYS = 7.0

#: 向量缓存条数上限。997 条 1024 维约占 4 MB，无上限会随记忆线性涨；
#: 留最近 2000 条足够覆盖「常被想起的那些」。
VECTOR_CACHE_SIZE = 2000

#: 情绪强度对衰减的影响上限。
#: |emotion|=1 时衰减速率降为 (1 - 0.95) = 5%，即半衰期延长约 20 倍。
#: 不设成 1.0 是因为「永不衰减」会让高情绪记忆无限堆积、挤占预算。
EMOTION_DECAY_RESISTANCE = 0.95

#: 对外（返回给模型 / 前端）可见的字段。embedding 永不出包：
#: 一个 1536 维向量被拼进工具回填会直接顶爆上下文。
PUBLIC_FIELDS = (
    "id",
    "content",
    "importance",
    "created_at",
    "last_accessed",
    "metadata",
)

_lock = threading.RLock()

#: 内容里的聊天来源标记。当前版本写 ``[聊天ID:...]``，更早的版本写 ``[群ID:...]``。
_CHAT_TAG = re.compile(r"\[(?:聊天|群)ID\s*:\s*([^\]]+)\]")

#: 人物来源标记。``bot`` 表示她自己说的话，统一映射到 ``SELF_SUBJECT``。
_PERSON_TAG = re.compile(r"\[人物ID\s*:\s*([^\]]+)\]")


def chat_scope(metadata: dict[str, Any] | None, content: str = "") -> str:
    """一条记忆属于哪个会话，解析不出来时返回空串。

    三个来源，按可信度：

    1. ``metadata["chat_id"]``（当前版本写入）
    2. ``metadata["group_id"]``（更早版本写入——键名改过，旧数据仍在库里）
    3. 内容里的 ``[聊天ID:x]`` / ``[群ID:x]``（与 1、2 同时写入，兜底用）

    返回空串表示**没有会话归属**（真正的全局记忆，比如她自己的经历）。
    调用方若在会话内取用，必须按 ``chat_scope(...) == 会话ID`` 判断是否越界：
    读不出归属的旧数据不能当成「哪儿都能用」，那正是跨群泄漏的来源。
    """
    for key in ("chat_id", "group_id"):
        value = str((metadata or {}).get(key) or "").strip()
        if value:
            return value
    match = _CHAT_TAG.search(content or "")
    if match:
        return match.group(1).strip()
    return ""


def person_scope(metadata: dict[str, Any] | None, content: str = "") -> str:
    """一条记忆关于谁，解析不出来时返回空串。

    与 ``chat_scope`` 同构：先看 ``metadata["subject"]``，再退回内容里的
    ``[人物ID:x]``。这样历史数据（subject 还没有写入）也能按人隔离——
    用「读不出来就当哪儿都能用」来兜底，正是跨人串记忆的来源。
    """
    value = str((metadata or {}).get("subject") or "").strip()
    if value:
        return value
    match = _PERSON_TAG.search(content or "")
    if not match:
        return ""
    who = match.group(1).strip()
    return SELF_SUBJECT if who == "bot" else who


def is_expired(metadata: dict[str, Any] | None, now: float | None = None) -> bool:
    """这条记忆是否已过有效期。没有 valid_until 的永久有效。"""
    stamp = _float_or((metadata or {}).get(VALID_UNTIL_KEY), 0.0)
    if stamp <= 0:
        return False
    return stamp <= (time.time() if now is None else now)


def public_view(memory: dict[str, Any]) -> dict[str, Any]:
    """裁掉 embedding，只留模型看得懂的字段。"""
    view = {k: memory[k] for k in PUBLIC_FIELDS if k in memory}
    for key in (
        "similarity",
        "effective_importance",
        "vector_similarity",
        "lexical_similarity",
        "lexical_fallback",
    ):
        if key in memory:
            view[key] = memory[key]
    return view


def _float_or(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _now() -> float:
    return time.time()


#: 关键词兜底的分词分隔符。没有 embedding 模型时用它把查询拆成词。
_TOKEN_SPLIT = re.compile(r"[\s,，。；;:：!！?？\-—_/|()（）\[\]【】\"'“”·]+")

#: CJK 字符：这类语言没有空格，按二字切分比整句匹配可靠。
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

#: 单次检索最多用多少个词，避免长查询把扫描成本放大。
MAX_QUERY_TOKENS = 12


def _query_tokens(query: str) -> list[str]:
    """把查询拆成用于字面匹配的词，去重保序。"""
    tokens: list[str] = []
    for part in _TOKEN_SPLIT.split(query or ""):
        part = part.strip().lower()
        if len(part) < 2:
            continue
        if _CJK_RE.search(part):
            tokens.extend(part[i : i + 2] for i in range(len(part) - 1))
        else:
            tokens.append(part)
    seen: set[str] = set()
    unique: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            unique.append(token)
    return unique[:MAX_QUERY_TOKENS]


#: FTS5 的 CJK 切分：unicode61 不会自己切中文，写入前先展开成
#: 单字 + 二字 token 流。``#4412`` 这类编号走独立的字母数字词。
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-z0-9_]+")


def _fts_tokens(text: str) -> list[str]:
    """把一段文本展开成 FTS5 可检索的 token 流。

    - 中文连续段：每个字 + 每两个相邻字（``布丁`` → ``布 丁 布丁``）；
    - 其他：小写字母 / 数字词（``#4412`` → ``4412``）。
    """
    lowered = str(text or "").lower()
    tokens: list[str] = []
    for match in _CJK_RUN_RE.finditer(lowered):
        run = match.group()
        tokens.extend(run)
        tokens.extend(run[index : index + 2] for index in range(len(run) - 1))
    for word in _WORD_RE.findall(_CJK_RUN_RE.sub(" ", lowered)):
        if len(word) >= 2:
            tokens.append(word)
    return tokens


def _fts_content(text: str) -> str:
    return " ".join(_fts_tokens(text))


def _fts_match(query: str) -> str:
    """构造 MATCH 表达式；所有 term 用 OR 连接，避免长查询过严。"""
    tokens = _fts_tokens(query)
    if not tokens:
        return ""
    return " OR ".join(f'"{token}"' for token in tokens)


def _minmax(values: dict[int, float]) -> dict[int, float]:
    """把一轨分数压到 0..1；只有一个候选时给 1。"""
    if not values:
        return {}
    low = min(values.values())
    high = max(values.values())
    if high <= low:
        return dict.fromkeys(values, 1.0)
    span = high - low
    return {key: (value - low) / span for key, value in values.items()}


def _row_without_embedding(row: tuple[Any, ...]) -> dict[str, Any]:
    """行 → dict，但不解析 embedding 列（筛选阶段用不到它）。"""
    return {
        "id": int(row[0]),
        "content": row[1],
        "importance": float(row[3]),
        "decay_rate": float(row[4]),
        "metadata": json.loads(row[5]) if row[5] else {},
        "created_at": float(row[6]),
        "last_accessed": float(row[7]),
    }


def _passes_scope(
    mem: dict[str, Any],
    scope: str | None,
    who: str | None,
    now: float,
    include_self: bool,
) -> bool:
    """会话 / 主体 / 归并 / 过期四道过滤；向量与字面两轨共用。"""
    meta = mem.get("metadata") or {}
    content = str(mem.get("content") or "")
    if scope is not None:
        row_chat = chat_scope(meta, content)
        if row_chat and row_chat != scope:
            return False
    if who is not None:
        row_subject = person_scope(meta, content)
        if (
            row_subject
            and row_subject != who
            and not (include_self and row_subject == SELF_SUBJECT)
        ):
            return False
    if meta.get(CONSOLIDATED_KEY):
        return False
    return not is_expired(meta, now)


def _batch_similarity(query_embedding: list[float], vectors: list[Any]) -> list[float]:
    """一次性算完全部余弦相似度，维度不同的按 0 处理。

    逐条走纯 Python 循环时，1000 条 1024 维要 ~80ms，而矩阵乘只要 ~25ms；
    而真正的瓶颈其实是上游的 JSON 解析，所以这里按维度分组，把可比的
    向量一起丢给 numpy。没有 numpy 时静默退回逐条计算。
    """
    if not vectors:
        return []
    if np is None or not query_embedding:
        return [_cosine_similarity(query_embedding, vec) for vec in vectors]

    result = [0.0] * len(vectors)
    query = np.asarray(query_embedding, dtype=np.float32)
    query_norm = float(np.linalg.norm(query)) or 1.0
    unit_query = query / query_norm
    # 维度不同的向量不可比，保持 0；同维度的批量矩阵乘一次算完。
    for dim, indexes in _group_by_dim(vectors).items():
        if dim != query.shape[0]:
            continue
        matrix = np.asarray([vectors[i] for i in indexes], dtype=np.float32)
        row_norms = np.linalg.norm(matrix, axis=1)
        scored = (matrix @ unit_query) / np.where(row_norms == 0, 1.0, row_norms)
        for offset, index in enumerate(indexes):
            result[index] = float(scored[offset])
    return result


def _group_by_dim(vectors: list[list[float]]) -> dict[int, list[int]]:
    """按向量维度分组，返回 {维度: 下标列表}。"""
    groups: dict[int, list[int]] = {}
    for index, vector in enumerate(vectors):
        groups.setdefault(len(vector), []).append(index)
    return groups


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    # 维度不同说明向量来自不同 embedding 模型：此时 zip 会静默截断成前缀比较，
    # 算出看似合理的相似度。直接判定不可比，比给出错误答案安全。
    if not a or not b or len(a) != len(b):
        return 0.0
    la = 0.0
    lb = 0.0
    dot = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        la += x * x
        lb += y * y
    if la <= 0 or lb <= 0:
        return 0.0
    return dot / (math.sqrt(la) * math.sqrt(lb))


class MemoryDB:
    """Memory DB implemented on top of ATRI.utils.sqlite.DataBase (file: agent.db)

    Table: memories
    Columns (order matters for select_all results):
      id, content, embedding, importance, decay_rate, metadata, created_at, last_accessed
    """

    def __init__(self, db_name: str = "agent.db") -> None:
        # Create/open database and ensure table exists
        self._db = DataBase(db_name)
        self._fts_enabled = False
        self._init_fts()
        table_content = (
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " content TEXT NOT NULL,"
            " embedding TEXT NOT NULL,"
            " importance REAL NOT NULL DEFAULT 1.0,"
            " decay_rate REAL NOT NULL DEFAULT 1e-7,"
            " metadata TEXT DEFAULT '{}',"
            " created_at REAL NOT NULL,"
            " last_accessed REAL NOT NULL"
        )
        #: v2：新增 FTS5 副表；旧库在下方迁移里回填。
        self._table = self._db.get_table(
            "memories", table_content, 2, self._migrate_memories_v2
        )
        #: 向量副表：float32 BLOB，model 列是模型标识的唯一权威来源。
        self._vectors_table = self._db.get_table(
            "memory_vectors",
            "id INTEGER PRIMARY KEY, model TEXT DEFAULT '', dim INTEGER DEFAULT 0,"
            " vec BLOB",
            1,
        )
        #: 向量重建断点：每个模型各记一个最后处理到的行 id，重启后接着跑。
        self._rebuild_state_table = self._db.get_table(
            "memory_rebuild_state",
            "model TEXT PRIMARY KEY, cursor INTEGER NOT NULL DEFAULT 0,"
            " updated_at REAL NOT NULL DEFAULT 0",
            1,
        )
        #: 解析过的向量缓存：id → 向量，超出上限按最久未用淘汰。
        self._vectors: OrderedDict[int, Any] = OrderedDict()
        self._ensure_indexes()
        self._migrate_vectors()
        self._sync_embedding_models()
        self._ensure_fts()
        self._tune_connection()

    def _init_fts(self) -> None:
        """建立 contentless FTS5 表；老 SQLite 不支持时静默退回纯向量。"""
        try:
            connection = getattr(self._db, "_connection", None)
            if connection is None:
                return
            connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5("
                "tokens, tokenize='unicode61', content='', contentless_delete=1)"
            )
            connection.commit()
            self._fts_enabled = True
        except Exception as exc:
            self._fts_enabled = False
            log.warning(f"记忆 FTS5 初始化失败，退回纯向量检索：{exc}")

    def _migrate_memories_v2(self, connection, old_version: int) -> None:
        """memories 1 → 2：回填 ``memories_fts``。"""
        if old_version >= 2 or not self._fts_enabled:
            return
        self._rebuild_fts(connection)

    def _rebuild_fts(self, connection) -> None:
        """按主表内容整表重建 FTS；失败只告警，不阻断启动。"""
        if not self._fts_enabled:
            return
        try:
            rows = connection.execute("SELECT id, content FROM memories").fetchall()
            with connection:
                connection.execute("DELETE FROM memories_fts")
                connection.executemany(
                    "INSERT INTO memories_fts (rowid, tokens) VALUES (?, ?)",
                    [
                        (int(mem_id), _fts_content(str(content or "")))
                        for mem_id, content in rows
                    ],
                )
            if rows:
                log.info(f"已回填 {len(rows)} 条记忆到 FTS5 索引")
        except Exception as exc:
            log.warning(f"记忆 FTS5 回填失败，字面检索暂时不可用：{exc}")

    def _ensure_fts(self) -> None:
        """主表与 FTS 行数不一致时重建，兜住旧库与手工写入。"""
        if not self._fts_enabled:
            return
        try:
            connection = getattr(self._db, "_connection", None)
            if connection is None:
                return
            main = int(
                connection.execute("SELECT count(*) FROM memories").fetchone()[0]
            )
            indexed = int(
                connection.execute("SELECT count(*) FROM memories_fts").fetchone()[0]
            )
            if main != indexed:
                self._rebuild_fts(connection)
        except Exception as exc:
            log.warning(f"记忆 FTS5 一致性检查失败：{exc}")

    @staticmethod
    def _write_vector_tx(cursor, mem_id: int, vector: Any, model: str = "") -> None:
        """事务内写向量副表（整块覆盖）。"""
        values = list(vector or [])
        if np is not None:
            packed = np.asarray(values, dtype=np.float32).tobytes()
        else:
            packed = array.array("f", [float(v) for v in values]).tobytes()
        cursor.execute(
            "INSERT INTO memory_vectors (id, model, dim, vec) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET"
            " model = excluded.model, dim = excluded.dim, vec = excluded.vec",
            (int(mem_id), str(model or ""), len(values), packed),
        )

    def _write_fts_tx(self, cursor, mem_id: int, content: str) -> None:
        """事务内同步 FTS 行；先删后插，更新与新增同一路径。"""
        if not self._fts_enabled:
            return
        cursor.execute("DELETE FROM memories_fts WHERE rowid = ?", (int(mem_id),))
        cursor.execute(
            "INSERT INTO memories_fts (rowid, tokens) VALUES (?, ?)",
            (int(mem_id), _fts_content(content)),
        )

    def _parsed_vector(self, mem_id: int, legacy: str = "") -> Any:
        """取缓存里的向量；未命中就读副表（副表缺失时退回旧 JSON 列）。"""
        cache = getattr(self, "_vectors", None)
        if cache is None:
            cache = self._vectors = OrderedDict()
        if mem_id in cache:
            cache.move_to_end(mem_id)
            return cache[mem_id]
        vector = self._load_vector(mem_id, legacy)
        cache[mem_id] = vector
        while len(cache) > VECTOR_CACHE_SIZE:
            cache.popitem(last=False)
        return vector

    def _load_vector(self, mem_id: int, legacy: str = "") -> Any:
        """从副表读一条向量，float32 BLOB 直接 frombuffer，不经 JSON。"""
        table = getattr(self, "_vectors_table", None)
        res = table.select("vec, dim, model", {"id": int(mem_id)}) if table else []
        if not res or not res[0][0]:
            if legacy:
                decoded = json.loads(legacy)
                return (
                    np.asarray(decoded, dtype=np.float32) if np is not None else decoded
                )
            return np.zeros(0, dtype=np.float32) if np is not None else []
        blob = res[0][0]
        if np is None:
            return list(array.array("f", blob)) if blob else []
        dim = int(res[0][1] or 0)
        flat = np.frombuffer(blob, dtype=np.float32)
        return flat if not dim else flat.reshape(dim)

    def _vector_len(self, mem_id: int) -> int:
        """实际存下来的向量维度；没有向量时返回 0（不解析内容）。"""
        table = getattr(self, "_vectors_table", None)
        if table is None:
            return 0
        res = table.select("dim", {"id": int(mem_id)})
        return int(res[0][0] or 0) if res else 0

    def _vector_model(self, mem_id: int) -> str:
        """这条向量是由哪个模型生成的；没记录时返回空串。"""
        res = self._vectors_table.select("model", {"id": int(mem_id)})
        return str(res[0][0] or "") if res else ""

    def _vector_meta_map(self) -> dict[int, tuple[str, int]]:
        """一次性读出全部向量的 (模型, 维度)，筛选不必逐行查库或解 JSON。"""
        rows = self._vectors_table.select_all("id, model, dim")
        return {int(row[0]): (str(row[1] or ""), int(row[2] or 0)) for row in rows}

    def _has_trusted_vector(self, mem_id: int, model: str) -> bool:
        """这条记忆是否已有一个可信的同模型向量。"""
        return self.is_vector_trusted(mem_id, model)

    def is_vector_trusted(self, mem_id: int, model_id: str) -> bool:
        """单条查询：它的向量是否可直接参与当前模型的检索。"""
        res = self._vectors_table.select("model, dim", {"id": int(mem_id)})
        if not res:
            return False
        return int(res[0][1] or 0) > 0 and str(res[0][0] or "") == str(model_id or "")

    def vector_model(self, mem_id: int) -> str:
        """公开给管理端/补算用的当前向量模型标识。"""
        return self._vector_model(int(mem_id))

    def _write_vector(self, mem_id: int, vector: Any, model: str = "") -> None:
        """写一条向量到副表（整块覆盖）。行不存在时先建。"""
        values = list(vector or [])
        if np is not None:
            packed = np.asarray(values, dtype=np.float32).tobytes()
        else:
            packed = array.array("f", [float(v) for v in values]).tobytes()
        if not self._vectors_table.select("id", {"id": int(mem_id)}):
            self._vectors_table.insert({"id": int(mem_id)})
        self._vectors_table.update(
            {"model": str(model or ""), "dim": len(values), "vec": packed},
            {"id": int(mem_id)},
        )
        cache = getattr(self, "_vectors", None)
        if cache is not None:
            cache.pop(int(mem_id), None)

    def _migrate_vectors(self) -> None:
        """把主表里遗留的 JSON 向量搬进副表，搬完就清空主表那一列。

        幂等：副表已有记录的行直接跳过。搬完主表的 embedding 只留空串，
        于是 select_all 不再拖着 20 MB 文本走。
        """
        try:
            with self._db.get_exist_table("memories").get_cursor() as cursor:
                cursor.execute("SELECT id, embedding, metadata FROM memories")
                pending = [row for row in cursor.cursor.fetchall() if row[1]]
        except Exception as exc:
            log.warning(f"检查待迁移向量失败：{exc}")
            return
        if not pending:
            return
        migrated = 0
        # 整批一个事务：逐条 select+update 会让 997 行拖到十几秒。
        with self._db.get_exist_table("memory_vectors").get_cursor() as cursor:
            for mem_id, raw, raw_meta in pending:
                try:
                    values = json.loads(raw)
                except (TypeError, ValueError):
                    values = []
                try:
                    meta = json.loads(raw_meta) if raw_meta else {}
                except (TypeError, ValueError):
                    meta = {}
                model = str(
                    meta.get(_LEGACY_EMBEDDING_MODEL_KEY) or ""
                    if isinstance(meta, dict)
                    else ""
                )
                if np is not None:
                    packed = np.asarray(values or [], dtype=np.float32).tobytes()
                else:
                    packed = array.array(
                        "f", [float(v) for v in values or []]
                    ).tobytes()
                cursor.execute(
                    "INSERT OR REPLACE INTO memory_vectors (id, model, dim, vec)"
                    " VALUES (?, ?, ?, ?)",
                    (int(mem_id), model, len(values or []), packed),
                )
                migrated += 1
        with self._db.get_exist_table("memories").get_cursor() as cursor:
            cursor.execute("UPDATE memories SET embedding = ''")
        if migrated:
            log.info(f"已把 {migrated} 条记忆向量迁到 memory_vectors（float32 BLOB）")
            self._vacuum_once()
            self._vectors.clear()

    def _sync_embedding_models(self) -> None:
        """把旧数据 metadata.embedding_model 搬到 memory_vectors.model 并清掉。

        ``memory_vectors.model`` 是独立列（也是唯一权威来源）：检索过滤与重建
        扫描都不再解析 metadata JSON。迁移幂等，老库启动时自动完成。
        """
        try:
            with self._db.get_exist_table("memories").get_cursor() as cursor:
                cursor.execute("SELECT id, metadata FROM memories")
                rows = cursor.cursor.fetchall()
            if not rows:
                return
            moved = 0
            vector_models = {
                int(mem_id): str(model or "")
                for mem_id, model in self._vectors_table.select_all("id, model")
            }
            updates: list[tuple[str, int]] = []
            vector_updates: list[tuple[str, int]] = []
            for mem_id, raw_meta in rows:
                if not raw_meta:
                    continue
                try:
                    meta = json.loads(raw_meta)
                except (TypeError, ValueError):
                    continue
                if (
                    not isinstance(meta, dict)
                    or _LEGACY_EMBEDDING_MODEL_KEY not in meta
                ):
                    continue
                model = str(meta.pop(_LEGACY_EMBEDDING_MODEL_KEY) or "")
                updates.append((json.dumps(meta, ensure_ascii=False), int(mem_id)))
                if (
                    model
                    and int(mem_id) in vector_models
                    and not vector_models[int(mem_id)]
                ):
                    vector_updates.append((model, int(mem_id)))
                    vector_models[int(mem_id)] = model
                moved += 1
            if not updates:
                return
            with self._db.transaction() as cursor:
                cursor.executemany(
                    "UPDATE memories SET metadata = ? WHERE id = ?", updates
                )
                if vector_updates:
                    cursor.executemany(
                        "UPDATE memory_vectors SET model = ? WHERE id = ?",
                        vector_updates,
                    )
            log.info(f"已把 {moved} 条记忆的模型标识迁到 memory_vectors.model")
        except Exception as exc:
            log.warning(f"迁移记忆模型标识失败（不影响检索）：{exc}")

    def _vacuum_once(self) -> None:
        """迁移后回收空闲页：22 MB 的库实测能落到 4.5 MB。

        失败不影响功能——空闲页只是占空间，不占查询时间。
        """
        try:
            connection = getattr(self._db, "_connection", None)
            if connection is not None:
                connection.execute("VACUUM")
                connection.commit()
        except Exception as exc:
            log.debug(f"记忆库 VACUUM 跳过：{exc}")

    def _tune_connection(self) -> None:
        """这个负载是读多写少：mmap 让读取绕开 read() 系统调用。

        刻意**不**开 WAL——多出 -wal/-shm 两个文件会打乱现有备份脚本，
        收益不值这个麻烦。
        """
        try:
            connection = getattr(self._db, "_connection", None)
            if connection is not None:
                connection.execute("PRAGMA mmap_size = 268435456")
                connection.execute("PRAGMA cache_size = -16000")
        except Exception as exc:
            log.debug(f"记忆库 PRAGMA 调整失败（不影响功能）：{exc}")

    def _ensure_indexes(self) -> None:
        try:
            with self._db.get_exist_table("memories").get_cursor() as cursor:
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_memories_created "
                    "ON memories(created_at)"
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_memories_importance "
                    "ON memories(importance)"
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_memory_vectors_model "
                    "ON memory_vectors(model)"
                )
        except Exception as exc:
            log.warning(f"记忆索引创建失败：{exc}")

    def close(self) -> None:
        # underlying DataBase exposes disconnect
        self._db.disconnect()

    def _row_to_dict(self, row: tuple[Any, ...]) -> dict[str, Any]:
        """主表行 → dict。向量在副表，主表那一列只在迁移前有内容。"""
        mem_id = int(row[0])
        legacy = row[2]
        if legacy:
            try:
                vector = json.loads(legacy)
            except (TypeError, ValueError):
                vector = []
        else:
            vector = self._load_vector(mem_id)
            vector = (
                vector.tolist()
                if np is not None and hasattr(vector, "tolist")
                else list(vector)
            )
        return {
            "id": mem_id,
            "content": row[1],
            "embedding": vector,
            "importance": float(row[3]),
            "decay_rate": float(row[4]),
            "metadata": json.loads(row[5]) if row[5] else {},
            "created_at": float(row[6]),
            "last_accessed": float(row[7]),
            "embedding_model": self._vector_model(mem_id),
        }

    def add_memory(
        self,
        content: str,
        embedding: list[float],
        importance: float = 1.0,
        metadata: dict[str, Any] | None = None,
        decay_rate: float | None = None,
        conflict_threshold: float = 0.9,
        merge_strategy: str = "update",
        subject: str = "",
        emotion: float = 0.0,
        valid_until: float = 0.0,
        embedding_model: str = "",
    ) -> dict[str, Any]:
        if metadata is None:
            metadata = {}
        metadata = dict(metadata)
        # 兼容老调用方把模型写在 metadata 里；真正落库的是 memory_vectors.model。
        legacy_model = str(metadata.pop(_LEGACY_EMBEDDING_MODEL_KEY, "") or "")
        incoming_model = str(embedding_model or legacy_model or "")
        if valid_until:
            metadata = {**metadata, VALID_UNTIL_KEY: float(valid_until)}
        if decay_rate is None:
            decay_rate = DEFAULT_DECAY_RATE

        if subject:
            metadata = {**metadata, "subject": str(subject)}
        elif "subject" not in metadata:
            metadata = {**metadata, "subject": ""}
        emotion = max(-1.0, min(1.0, float(emotion or 0.0)))
        metadata = {**metadata, EMOTION_KEY: emotion}

        now = _now()

        # Linear scan for conflicts
        candidate = None
        incoming_subject = str(metadata.get("subject") or "")
        incoming_chat = str(metadata.get("chat_id") or "")
        with _lock:
            rows = self._table.select_all()
            for row in rows:
                row_meta = json.loads(row[5]) if row[5] else {}
                if str(row_meta.get("subject") or "") != incoming_subject:
                    continue
                if str(row_meta.get("chat_id") or "") != incoming_chat:
                    continue
                existing_emb = self._load_vector(int(row[0]))
                sim = _cosine_similarity(embedding, list(existing_emb))
                if sim >= conflict_threshold:
                    candidate = (row, sim)
                    break

            if candidate is None:
                meta_text = json.dumps(metadata, ensure_ascii=False)
                # 主表、向量副表、FTS 必须在同一事务里；lastrowid 直接拿到
                # 新 id，不再按内容反查（并发写同内容会串行到别的行）。
                with self._db.transaction() as cursor:
                    cursor.execute(
                        "INSERT INTO memories"
                        " (content, embedding, importance, decay_rate,"
                        " metadata, created_at, last_accessed)"
                        " VALUES (?, '', ?, ?, ?, ?, ?)",
                        (
                            content,
                            float(importance),
                            float(decay_rate),
                            meta_text,
                            now,
                            now,
                        ),
                    )
                    new_id = int(cursor.lastrowid)
                    self._write_vector_tx(cursor, new_id, embedding, incoming_model)
                    self._write_fts_tx(cursor, new_id, content)
                cache = getattr(self, "_vectors", None)
                if cache is not None:
                    cache.pop(new_id, None)
                return self.get_memory(new_id) or {
                    "id": new_id,
                    "content": content,
                    "embedding": list(embedding or []),
                    "importance": float(importance),
                    "decay_rate": float(decay_rate),
                    "metadata": metadata,
                    "created_at": now,
                    "last_accessed": now,
                }

            # Conflict resolution
            row, sim = candidate
            mid = int(row[0])
            existing_content = row[1]
            existing_emb = list(self._load_vector(mid))
            existing_importance = float(row[3])
            existing_meta = json.loads(row[5]) if row[5] else {}

            if merge_strategy == "skip":
                return self._row_to_dict(row)
            elif merge_strategy == "replace":
                with self._db.transaction() as cursor:
                    cursor.execute(
                        "UPDATE memories SET content = ?, embedding = '',"
                        " importance = ?, decay_rate = ?, metadata = ?,"
                        " last_accessed = ? WHERE id = ?",
                        (
                            content,
                            float(importance),
                            float(decay_rate),
                            json.dumps(metadata, ensure_ascii=False),
                            now,
                            mid,
                        ),
                    )
                    self._write_vector_tx(cursor, mid, embedding, incoming_model)
                    self._write_fts_tx(cursor, mid, content)
                cache = getattr(self, "_vectors", None)
                if cache is not None:
                    cache.pop(mid, None)
                result = self.get_memory(mid)
                return result if result is not None else self._row_to_dict(row)
            else:  # update / merge
                if content.strip() and content not in existing_content:
                    merged_content = existing_content + "\n[MERGED]\n" + content
                else:
                    merged_content = existing_content

                if embedding and importance > existing_importance:
                    merged_embedding = list(embedding)
                    merged_model = incoming_model
                else:
                    merged_embedding = list(existing_emb)
                    merged_model = self._vector_model(mid)

                merged_importance = max(existing_importance, importance)
                merged_meta = {**existing_meta, **(metadata or {})}
                old_emotion = float(existing_meta.get(EMOTION_KEY) or 0.0)
                new_emotion = float(metadata.get(EMOTION_KEY) or 0.0)
                merged_meta[EMOTION_KEY] = (
                    old_emotion if abs(old_emotion) >= abs(new_emotion) else new_emotion
                )
                if content.strip() and content not in existing_content:
                    absorbed = list(merged_meta.get("absorbed") or [])
                    absorbed.append(content)
                    merged_meta["absorbed"] = absorbed[-10:]

                model = merged_model
                with self._db.transaction() as cursor:
                    cursor.execute(
                        "UPDATE memories SET content = ?, embedding = '',"
                        " importance = ?, decay_rate = ?, metadata = ?,"
                        " last_accessed = ? WHERE id = ?",
                        (
                            merged_content,
                            float(merged_importance),
                            float(decay_rate),
                            json.dumps(merged_meta, ensure_ascii=False),
                            now,
                            mid,
                        ),
                    )
                    self._write_vector_tx(cursor, mid, merged_embedding, model)
                    self._write_fts_tx(cursor, mid, merged_content)
                cache = getattr(self, "_vectors", None)
                if cache is not None:
                    cache.pop(mid, None)
                result = self.get_memory(mid)
                return result if result is not None else self._row_to_dict(row)

    def query_by_vector(
        self,
        query_embedding: list[float],
        top_k: int = 5,
        min_similarity: float | None = None,
        apply_decay: bool = True,
        chat_id: str | None = None,
        subject: str | None = None,
        include_self: bool = True,
        embedding_model: str | None = None,
    ) -> list[dict[str, Any]]:
        """按向量检索。

        :param chat_id: 会话隔离。给定后只返回**本会话**与**全局**（metadata 无
            chat_id）的记忆。为 None 时不做过滤——仅限后台/运维用途，
            对话链路必须传，否则 A 群的事实会被 B 群检索到。
        :param subject: 「关于谁」。给定后只返回该主体的记忆。
        :param include_self: 是否把 ``subject == SELF_SUBJECT``（亚托莉自己的
            经历）也算进来。自己的记忆不涉及他人隐私，默认放开。
        :param embedding_model: 当前 embedding 模型的真实 id。给定后，
            **由别的模型生成的向量不参与打分**——不同语义空间的余弦值
            看着合理、实际无意义，混算等于随机召回。
            标识为空（老数据 / 换模型前的记录）同样排除：无法证明可比，
            就当作不可比。
        """
        top_k = max(1, min(int(top_k), 20))
        if min_similarity is not None:
            min_similarity = min(1.0, max(0.0, float(min_similarity)))
        scope = str(chat_id) if chat_id is not None else None
        who = str(subject) if subject is not None else None
        model_id = str(embedding_model) if embedding_model else None
        now = _now()
        with _lock:
            rows = self._table.select_all()
            vector_meta = self._vector_meta_map() if model_id is not None else {}

        # 先按元数据筛掉不要的行，再解析 embedding：解析 JSON 向量是全表扫描里
        # 最贵的一步（997 行实测 0.35s，约占七成），为用不上的行付这笔钱没意义。
        survivors: list[dict[str, Any]] = []
        legacy_vectors: list[str] = []
        for row in rows:
            mem = _row_without_embedding(row)
            meta = mem["metadata"]
            if scope is not None:
                # 旧数据用 group_id（键名改过），也有只带内容标记的，
                # 一律按 chat_scope 解析；解析不出来才算真正的全局记忆。
                row_chat = chat_scope(meta, mem["content"])
                if row_chat and row_chat != scope:
                    continue
            if who is not None:
                # 历史行的 subject 是空的，按内容里的 [人物ID] 兜底解析，
                # 否则这些记忆对谁都可见。
                row_subject = person_scope(meta, mem["content"])
                if (
                    row_subject
                    and row_subject != who
                    and not (include_self and row_subject == SELF_SUBJECT)
                ):
                    continue
            if meta.get(CONSOLIDATED_KEY):
                # 已被概括过的原记忆退出检索，改由聚合后的那条代表它。
                continue
            if is_expired(meta, now):
                # 过期的事实留着只会让她说错话，不删但要退出检索。
                continue
            if model_id is not None:
                row_model, row_dim = vector_meta.get(mem["id"], ("", 0))
                if row_dim <= 0 or row_model != model_id:
                    continue
            survivors.append(mem)
            legacy_vectors.append(row[2] or "")

        if not survivors:
            return []
        vectors = [
            self._parsed_vector(mem["id"], legacy)
            for mem, legacy in zip(survivors, legacy_vectors, strict=True)
        ]
        sims = _batch_similarity(query_embedding, vectors)

        scored: list[tuple[float, dict[str, Any]]] = []
        for mem, vector, sim in zip(survivors, vectors, sims, strict=True):
            mem["embedding"] = vector.tolist() if np is not None else list(vector)
            if min_similarity is not None and sim < min_similarity:
                continue
            if apply_decay:
                age = now - mem["created_at"]
                effective = mem["importance"] * math.exp(-mem["decay_rate"] * age)
            else:
                effective = mem["importance"]
            mem["similarity"] = sim
            mem["effective_importance"] = effective
            scored.append((sim * (1.0 + effective), mem))

        scored.sort(key=lambda t: t[0], reverse=True)
        return [m for _, m in scored[:top_k]]

    def query_by_fts(
        self,
        query: str,
        top_k: int = 5,
        apply_decay: bool = True,
        chat_id: str | None = None,
        subject: str | None = None,
        include_self: bool = True,
    ) -> list[dict[str, Any]]:
        """FTS5 字面检索：BM25 排序，专名 / 编号 / 日期比朴素包含可靠。"""
        if not self._fts_enabled:
            return []
        match = _fts_match(query)
        if not match:
            return []
        top_k = max(1, min(int(top_k), 20))
        scope = str(chat_id) if chat_id is not None else None
        who = str(subject) if subject is not None else None
        now = _now()
        limit = max(20, top_k * 4)
        try:
            connection = getattr(self._db, "_connection", None)
            if connection is None:
                return []
            hits = connection.execute(
                "SELECT rowid, bm25(memories_fts) FROM memories_fts"
                " WHERE memories_fts MATCH ?"
                " ORDER BY bm25(memories_fts) LIMIT ?",
                (match, limit),
            ).fetchall()
        except Exception as exc:
            log.warning(f"记忆字面检索失败，退回关键词：{exc}")
            return []
        if not hits:
            return []
        scores = {int(rowid): -float(score or 0.0) for rowid, score in hits}
        ids = ", ".join(str(mem_id) for mem_id in scores)
        with _lock:
            rows = self._table.select(
                "id, content, embedding, importance, decay_rate, metadata,"
                " created_at, last_accessed",
                f"id IN ({ids})",
            )
        results: list[dict[str, Any]] = []
        for row in rows:
            mem = _row_without_embedding(row)
            if not _passes_scope(mem, scope, who, now, include_self):
                continue
            similarity = scores.get(mem["id"], 0.0)
            if apply_decay:
                age = now - mem["created_at"]
                effective = mem["importance"] * math.exp(-mem["decay_rate"] * age)
            else:
                effective = mem["importance"]
            mem["similarity"] = similarity
            mem["effective_importance"] = effective
            results.append(mem)
        results.sort(
            key=lambda mem: mem["similarity"] * (1.0 + mem["effective_importance"]),
            reverse=True,
        )
        return results[:top_k]

    def query_hybrid(
        self,
        query: str,
        query_embedding: list[float] | None = None,
        top_k: int = 5,
        min_similarity: float | None = None,
        apply_decay: bool = True,
        chat_id: str | None = None,
        subject: str | None = None,
        include_self: bool = True,
        embedding_model: str | None = None,
        vector_weight: float = 0.7,
        lexical_weight: float = 0.3,
    ) -> list[dict[str, Any]]:
        """稠密向量 + FTS 字面两轨，各自 min-max 归一后加权融合。

        两轨都只给候选，真正的会话 / 主体 / 归并 / 过期过滤在各自查询里做。
        没有 FTS 或没有向量时自动退化成单轨，不改变原有调用方语义。
        """
        top_k = max(1, min(int(top_k), 20))
        candidate_limit = max(20, top_k * 4)
        vector_rows = (
            self.query_by_vector(
                query_embedding,
                top_k=candidate_limit,
                min_similarity=min_similarity,
                apply_decay=apply_decay,
                chat_id=chat_id,
                subject=subject,
                include_self=include_self,
                embedding_model=embedding_model,
            )
            if query_embedding
            else []
        )
        lexical_rows = self.query_by_fts(
            query,
            top_k=candidate_limit,
            apply_decay=apply_decay,
            chat_id=chat_id,
            subject=subject,
            include_self=include_self,
        )
        fallback_ids: set[int] = set()
        if embedding_model:
            # 换模型/缺向量的行不参与向量打分，但内容还在：用 LIKE 语义的字面
            # 兜底把它们捞回来，固定基础分并打标，不与余弦值直接混比。
            fallback_rows = self.query_lexical_fallback(
                query,
                embedding_model,
                top_k=candidate_limit,
                apply_decay=apply_decay,
                chat_id=chat_id,
                subject=subject,
                include_self=include_self,
            )
            fallback_ids = {row["id"] for row in fallback_rows}
            for row in lexical_rows:
                if row["id"] in fallback_ids:
                    row["lexical_fallback"] = True
            known = {row["id"] for row in lexical_rows}
            lexical_rows.extend(row for row in fallback_rows if row["id"] not in known)
        if not lexical_rows:
            return vector_rows[:top_k]
        if not vector_rows:
            lexical_scores = {row["id"]: row["similarity"] for row in lexical_rows}
            normalized = _minmax(lexical_scores)
            for row in lexical_rows:
                row["similarity"] = normalized.get(row["id"], 0.0)
            return lexical_rows[:top_k]

        vector_scores = {row["id"]: row["similarity"] for row in vector_rows}
        lexical_scores = {row["id"]: row["similarity"] for row in lexical_rows}
        normalized_vector = _minmax(vector_scores)
        normalized_lexical = _minmax(lexical_scores)

        merged = {row["id"]: row for row in lexical_rows}
        merged.update({row["id"]: row for row in vector_rows})
        results: list[dict[str, Any]] = []
        for mem_id, row in merged.items():
            fused = vector_weight * normalized_vector.get(
                mem_id, 0.0
            ) + lexical_weight * normalized_lexical.get(mem_id, 0.0)
            row["similarity"] = fused
            row["vector_similarity"] = vector_scores.get(mem_id, 0.0)
            row["lexical_similarity"] = lexical_scores.get(mem_id, 0.0)
            if mem_id in fallback_ids:
                row["lexical_fallback"] = True
            results.append(row)
        results.sort(
            key=lambda mem: mem["similarity"] * (1.0 + mem["effective_importance"]),
            reverse=True,
        )
        return results[:top_k]

    def query_by_lexical(
        self,
        query: str,
        top_k: int = 5,
        apply_decay: bool = True,
        chat_id: str | None = None,
        subject: str | None = None,
        include_self: bool = True,
    ) -> list[dict[str, Any]]:
        """关键词兜底检索：没有 embedding 模型时用，按字面命中数与重要度排序。

        精度不如向量检索，但比「查不到」好：没配向量模型的部署至少还能由
        关键词想起相关的事。``similarity`` 用命中词占比表示，口径与向量一致。
        """
        top_k = max(1, min(int(top_k), 20))
        tokens = _query_tokens(query)
        if not tokens:
            return []
        scope = str(chat_id) if chat_id is not None else None
        who = str(subject) if subject is not None else None
        now = _now()
        with _lock:
            rows = self._table.select_all()

        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            # 关键词检索不需要向量，省掉这一步 JSON 解析。
            mem = _row_without_embedding(row)
            content = str(mem["content"] or "").lower()
            if not content:
                continue
            meta = mem["metadata"] or {}
            if scope is not None:
                row_chat = chat_scope(meta, mem["content"])
                if row_chat and row_chat != scope:
                    continue
            if who is not None:
                row_subject = person_scope(meta, mem["content"])
                if (
                    row_subject
                    and row_subject != who
                    and not (include_self and row_subject == SELF_SUBJECT)
                ):
                    continue
            if meta.get(CONSOLIDATED_KEY):
                continue
            if is_expired(meta, now):
                continue
            hits = sum(1 for token in tokens if token in content)
            if not hits:
                continue
            similarity = hits / len(tokens)
            if apply_decay:
                age = now - mem["created_at"]
                effective = mem["importance"] * math.exp(-mem["decay_rate"] * age)
            else:
                effective = mem["importance"]
            mem["similarity"] = similarity
            mem["effective_importance"] = effective
            mem["lexical_fallback"] = True
            scored.append((similarity * (1.0 + effective), mem))

        scored.sort(key=lambda t: t[0], reverse=True)
        return [m for _, m in scored[:top_k]]

    def query_lexical_fallback(
        self,
        query: str,
        current_model: str,
        top_k: int = 5,
        apply_decay: bool = True,
        chat_id: str | None = None,
        subject: str | None = None,
        include_self: bool = True,
    ) -> list[dict[str, Any]]:
        """重建窗口内的词法兜底：只捞向量不可信的行。

        用内容子串匹配（等价于 ``LIKE '%kw%'``），不用 FTS MATCH 专属语法，
        2 字中文关键词也能命中。命中给固定基础分 ``LEXICAL_FALLBACK_SIMILARITY``
        并标 ``lexical_fallback=True``，与向量轨各自归一、不直接比余弦值。
        """
        current = str(current_model or "")
        if not current:
            return []
        top_k = max(1, min(int(top_k), 20))
        tokens = _query_tokens(query)
        if not tokens:
            return []
        scope = str(chat_id) if chat_id is not None else None
        who = str(subject) if subject is not None else None
        now = _now()
        with _lock:
            rows = self._table.select_all()
            vector_meta = self._vector_meta_map()
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            mem = _row_without_embedding(row)
            row_model, row_dim = vector_meta.get(mem["id"], ("", 0))
            if row_dim > 0 and row_model == current:
                continue
            if not _passes_scope(mem, scope, who, now, include_self):
                continue
            content = str(mem["content"] or "").lower()
            if not content or not any(token in content for token in tokens):
                continue
            if apply_decay:
                age = now - mem["created_at"]
                effective = mem["importance"] * math.exp(-mem["decay_rate"] * age)
            else:
                effective = mem["importance"]
            mem["similarity"] = LEXICAL_FALLBACK_SIMILARITY
            mem["effective_importance"] = effective
            mem["lexical_fallback"] = True
            scored.append((LEXICAL_FALLBACK_SIMILARITY * (1.0 + effective), mem))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [m for _, m in scored[:top_k]]

    def vectors_needing_rebuild(
        self, model_id: str, limit: int = 100, after_id: int = 0
    ) -> list[dict[str, Any]]:
        """找出向量不可信的行：没有向量，或由别的模型生成的。

        模型标识只在 ``memory_vectors.model`` 这一列里读，不再解析 metadata
        JSON。标识为空的历史数据一律算不可信——无法证明可比就当不可比。
        ``after_id`` 用于断点续跑；按「重要度高、最近被想起」优先排序。
        """
        limit = max(1, int(limit))
        wanted = str(model_id or "")
        cursor = max(0, int(after_id or 0))
        with _lock:
            rows = self._table.select_all("id, content, importance, last_accessed")
            vector_meta = self._vector_meta_map()
        pending: list[tuple[float, float, dict[str, Any]]] = []
        for row in rows:
            mem_id = int(row[0])
            if cursor and mem_id <= cursor:
                continue
            row_model, row_dim = vector_meta.get(mem_id, ("", 0))
            if wanted and row_dim > 0 and row_model == wanted:
                continue
            pending.append(
                (
                    float(row[2]),
                    float(row[3] or 0.0),
                    {
                        "id": mem_id,
                        "content": row[1],
                        "model": row_model,
                    },
                )
            )
        pending.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in pending[:limit]]

    def count_vectors_needing_rebuild(self, model_id: str) -> int:
        """待补向量的条数，口径与 ``vectors_needing_rebuild`` 一致。"""
        wanted = str(model_id or "")
        with _lock:
            rows = self._table.select_all("id")
            vector_meta = self._vector_meta_map()
        count = 0
        for row in rows:
            row_model, row_dim = vector_meta.get(int(row[0]), ("", 0))
            if wanted and row_dim > 0 and row_model == wanted:
                continue
            count += 1
        return count

    def get_rebuild_cursor(self, model_id: str) -> int:
        """该模型上次重建处理到的行 id；没有记录返回 0。"""
        res = self._rebuild_state_table.select("cursor", {"model": str(model_id or "")})
        return int(res[0][0] or 0) if res else 0

    def set_rebuild_cursor(self, model_id: str, cursor: int) -> None:
        """持久化重建断点，进程重启后从断点继续。"""
        key = str(model_id or "")
        with _lock:
            exists = self._rebuild_state_table.select("model", {"model": key})
            if exists:
                self._rebuild_state_table.update(
                    {"cursor": max(0, int(cursor)), "updated_at": _now()},
                    {"model": key},
                )
            else:
                self._rebuild_state_table.insert(
                    {
                        "model": key,
                        "cursor": max(0, int(cursor)),
                        "updated_at": _now(),
                    }
                )

    def update_embedding(
        self,
        mem_id: int,
        vector: list[float],
        model_id: str,
        expected_model: str = "",
    ) -> bool:
        """补一条记忆的向量。带上旧标识做乐观锁，避免并发重复计费。

        模型标识落在 ``memory_vectors.model`` 独立列；补算是后台动作，
        不算「被想起」：不动 last_accessed。
        """
        with _lock:
            res = self._table.select("id", {"id": mem_id})
            if not res:
                return False
            current = self._vector_model(int(mem_id))
            if current != str(expected_model or ""):
                return False
            with self._db.transaction() as cursor:
                self._write_vector_tx(cursor, int(mem_id), vector, model_id)
            cache = getattr(self, "_vectors", None)
            if cache is not None:
                cache.pop(int(mem_id), None)
        return True

    def unconsolidated_groups(
        self,
        min_size: int,
        limit: int,
        *,
        min_age_days: float = 0.0,
    ) -> list[dict[str, Any]]:
        """找出攒够条数的 (会话, 主体) 组，按「最久未整理」优先。

        人不会同时保留「她昨天说怕冷」「她前天说怕冷」——记住的是一个印象。
        这里只负责分组与挑候选，怎么概括交给模型。
        """
        cutoff = _now() - float(min_age_days) * 86400.0
        with _lock:
            rows = self._table.select_all()
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            mem = _row_without_embedding(row)
            meta = mem["metadata"] or {}
            if meta.get(CONSOLIDATED_KEY):
                continue
            if mem["created_at"] > cutoff:
                continue
            if is_expired(meta):
                continue
            key = (
                chat_scope(meta, mem["content"]),
                person_scope(meta, mem["content"]),
            )
            groups.setdefault(key, []).append(mem)
        ready = [
            {
                "chat_id": chat,
                "subject": who,
                "memories": sorted(items, key=lambda m: m["created_at"]),
            }
            for (chat, who), items in groups.items()
            if len(items) >= max(2, int(min_size))
        ]
        ready.sort(key=lambda g: g["memories"][-1]["created_at"])
        return ready[: max(1, int(limit))]

    def mark_consolidated(
        self, ids: list[int], summary_id: int, *, round_tag: str = ""
    ) -> int:
        """把被概括掉的原记忆标成已归并：退出检索，但留在库里可查。"""
        marked = 0
        with _lock:
            for mem_id in ids:
                res = self._table.select("metadata", {"id": int(mem_id)})
                if not res:
                    continue
                meta = json.loads(res[0][0]) if res[0][0] else {}
                meta[CONSOLIDATED_KEY] = summary_id
                if round_tag:
                    meta["consolidated_at"] = round_tag
                self._table.update(
                    {"metadata": json.dumps(meta, ensure_ascii=False)},
                    {"id": int(mem_id)},
                )
                marked += 1
        return marked

    def get_memory(self, mem_id: int) -> dict[str, Any] | None:
        res = self._table.select(
            "id, content, embedding, importance, decay_rate, metadata, created_at, last_accessed",
            {"id": mem_id},
        )
        if not res:
            return None
        return self._row_to_dict(res[0])

    def access_memory(
        self, mem_id: int, reinforce: float = 0.1
    ) -> dict[str, Any] | None:
        """采用并强化一条记忆。

        ``last_accessed`` 同时被前移：它既是「最近使用」的展示字段，也是
        增量衰减的基准（见 ``decay_all``）。不一起前移的话，一条被反复
        采用的记忆反而会因为 ``last_accessed`` 停滞而继续掉分。
        """
        now = _now()
        with _lock:
            res = self._table.select("importance, metadata", {"id": mem_id})
            if not res:
                return None
            new_importance = min(1.0, float(res[0][0]) + float(reinforce))
            meta = json.loads(res[0][1]) if res[0][1] else {}
            # 被反复想起的记忆要顺带把衰减游标也前移：否则下次结算会把
            # 「这几天没衰减」记在它头上，刚加的强化立刻被吃掉。
            meta[DECAY_CURSOR_KEY] = now
            self._table.update(
                {
                    "importance": new_importance,
                    "last_accessed": now,
                    "metadata": json.dumps(meta, ensure_ascii=False),
                },
                {"id": mem_id},
            )
        return self.get_memory(mem_id)

    def decay_all(self) -> None:
        """每轮遗忘：**增量**衰减，只掉「上一次衰减到现在」这一段。

        旧实现用 ``importance * exp(-decay_rate * (now - created_at))``，
        而 ``importance`` 本身已是衰减后的值，等于把同一段衰减反复累乘，
        再配上「跌破 1e-6 就 delete」，一年前的记忆跑几次日任务就没了。
        这里改用 ``last_accessed`` 作为增量基准：每天只衰减过去一天，
        并同时前移 ``last_accessed``，使下一次衰减不会重复计算同一段区间。

        P3 增加一层：**情绪强度调制衰减速率**。
        ``|emotion|`` 越高的记忆掉得越慢（被冒犯的事记很久），
        平淡的事实快速淡出——这是「像人」和「像档案」的分界。
        """
        now = _now()
        span_days = 0.0
        changed = 0
        with _lock:
            rows = self._table.select_all(
                "id, importance, decay_rate, last_accessed, metadata"
            )
            for row in rows:
                mid = int(row[0])
                importance = float(row[1])
                decay_rate = float(row[2])
                last_accessed = float(row[3]) if row[3] is not None else now
                meta = json.loads(row[4]) if row[4] else {}
                emotion = abs(float(meta.get(EMOTION_KEY) or 0.0))
                effective_rate = decay_rate * (
                    1.0 - EMOTION_DECAY_RESISTANCE * min(1.0, emotion)
                )
                cursor = _float_or(meta.get(DECAY_CURSOR_KEY), last_accessed)
                elapsed = max(0.0, now - cursor)
                span_days = max(span_days, elapsed / 86400.0)
                new_importance = max(
                    MIN_IMPORTANCE, importance * math.exp(-effective_rate * elapsed)
                )
                meta[DECAY_CURSOR_KEY] = now
                self._table.update(
                    {
                        "importance": new_importance,
                        "metadata": json.dumps(meta, ensure_ascii=False),
                    },
                    {"id": mid},
                )
                changed += 1
        if changed:
            try:
                from ..telemetry import telemetry

                telemetry.decay(count=changed, span_days=round(span_days, 2))
            except Exception:
                pass

    def purge_expired(self, grace_days: float = EXPIRED_GRACE_DAYS) -> int:
        """删掉过期超过宽限期的记忆，返回删除条数。

        过期当场就退出检索了（见 `query_by_vector` / `query_by_lexical`），
        但行一直留着：不删就等于数据库只增不减。宽限期的作用是给「时效写错」
        的记忆留一条命——模型把稳定偏好误判成有期限时，还能在到期后几天内
        从 WebUI 看到并手工救回来。

        连向量副表一起清，否则只剩一堆没有主表的孤儿向量。
        """
        now = _now()
        cutoff = now - max(0.0, float(grace_days)) * 86400.0
        expired_ids: list[int] = []
        with _lock:
            rows = self._table.select_all("id, metadata")
            for row in rows:
                meta = json.loads(row[1]) if row[1] else {}
                stamp = _float_or(meta.get(VALID_UNTIL_KEY), 0.0)
                # stamp <= 0 是永久有效，不参与清理。
                if stamp > 0 and stamp <= cutoff:
                    expired_ids.append(int(row[0]))
            if not expired_ids:
                return 0
            with self._db.transaction() as cursor:
                for mem_id in expired_ids:
                    cursor.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
                    cursor.execute("DELETE FROM memory_vectors WHERE id = ?", (mem_id,))
                    if self._fts_enabled:
                        cursor.execute(
                            "DELETE FROM memories_fts WHERE rowid = ?", (mem_id,)
                        )
            cache = getattr(self, "_vectors", None)
            if cache is not None:
                for mem_id in expired_ids:
                    cache.pop(mem_id, None)
        if expired_ids:
            log.info(f"清理了 {len(expired_ids)} 条过期记忆")
        return len(expired_ids)

    def all_memories(self) -> list[dict[str, Any]]:
        rows = self._table.select_all()
        return [self._row_to_dict(r) for r in rows]

    def list_rows(self) -> list[dict[str, Any]]:
        """不带向量的全部行；管理端浏览用，不解析 embedding。"""
        rows = self._table.select_all()
        models = self._vector_meta_map()
        result = []
        for row in rows:
            item = _row_without_embedding(row)
            item["embedding_model"] = models.get(item["id"], ("", 0))[0]
            result.append(item)
        return result

    def memories_by_date(self, date: str) -> list[dict[str, Any]]:
        """按自然日取记忆（日程生成用），不解析 embedding。"""
        rows = self._table.select(
            "id, content, importance, metadata, created_at, last_accessed",
            "1 = 1",
        )
        result = []
        for row in rows:
            if date_fromtimestamp(float(row[4])).isoformat() != date:
                continue
            result.append(
                {
                    "id": int(row[0]),
                    "content": row[1],
                    "importance": float(row[2]),
                    "metadata": json.loads(row[3]) if row[3] else {},
                    "created_at": float(row[4]),
                    "last_accessed": float(row[5]),
                }
            )
        return result
