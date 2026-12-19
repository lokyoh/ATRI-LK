import json
import threading
from datetime import date
from pathlib import Path

from ATRI.dir import PLUGIN_DATA_DIR
from ATRI.log import log

from .fortune_data import fortune, get_fortune

FORTUNE_DIR: Path = PLUGIN_DATA_DIR / "lkbot" / "fortune"
"""运势缓存目录，与今日运势图片 / Markdown 落点一致。"""

_LOCK = threading.RLock()

FARM_LUCKY_BONUS: dict[str, int] = {
    "大吉": 1,
    "凶": -1,
    "大凶": -1,
}
"""运势对农场幸运值的当日修正。"""

FISH_FORTUNE_TIER: dict[str, int] = {
    "大吉": 0,
    "吉": 1,
    "中吉": 1,
    "小吉": 2,
    "半吉": 2,
    "末吉": 2,
    "平": 2,
    "小凶": 3,
    "凶": 4,
    "大凶": 4,
}
"""运势映射到的钓鱼幸运档位（0 大吉 … 4 凶）。"""

NEUTRAL_FISH_FORTUNE_TIER = 2
"""没有运势记录或中间运势时使用的档位。"""


def _content_for(fortune_name: str) -> list[str]:
    for item in fortune:
        if item.get("fortune") == fortune_name:
            return [str(line) for line in item.get("content") or []]
    return []


def _normalize_fortune(info: dict) -> dict:
    name = str(info.get("fortune") or "")
    try:
        level = int(info.get("level") or 0)
    except (TypeError, ValueError):
        level = 0
    content = info.get("content")
    if not isinstance(content, list) or not content:
        content = _content_for(name)
    if not content:
        content = [""]
    return {
        "date": str(info.get("date") or date.today().isoformat()),
        "fortune": name,
        "level": level,
        "content": [str(line) for line in content],
    }


def save_today_fortune(
    user_id: str | int,
    fortune_name: str,
    level: int = 0,
    *,
    content: list[str] | None = None,
) -> bool:
    """把今日抽到的运势记录到 JSON，供农场 / 钓鱼联动读取。"""
    try:
        FORTUNE_DIR.mkdir(parents=True, exist_ok=True)
        path = FORTUNE_DIR / f"{user_id}.json"
        payload = {
            "date": date.today().isoformat(),
            "fortune": str(fortune_name),
            "level": int(level),
        }
        if content is not None:
            payload["content"] = [str(line) for line in content]
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception as exc:
        log.warning(f"记录今日运势失败：{type(exc).__name__}: {exc}")
        return False


def get_today_fortune(user_id: str | int | None) -> dict | None:
    """读取用户今日的运势记录；未抽过、过期或文件损坏时返回 None。"""
    if user_id is None:
        return None
    path = FORTUNE_DIR / f"{user_id}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("date") != date.today().isoformat():
        return None
    return data


def get_or_create_today_fortune(user_id: str | int | None) -> dict | None:
    """取用户今日运势；尚无记录时立即抽取并落盘，保证全天口径一致。

    农场 / 钓鱼与 ``/运势`` 都走这里，谁先触发谁决定当天运势，之后只读不重抽。
    """
    if user_id is None:
        return None
    with _LOCK:
        info = get_today_fortune(user_id)
        if info is not None:
            return _normalize_fortune(info)
        ft = get_fortune()
        name = str(ft.get("fortune") or "")
        try:
            level = int(ft.get("level") or 0)
        except (TypeError, ValueError):
            level = 0
        content = [str(line) for line in ft.get("content") or []]
        save_today_fortune(user_id, name, level, content=content)
        return {
            "date": date.today().isoformat(),
            "fortune": name,
            "level": level,
            "content": content or [""],
        }


def farm_lucky_bonus(user_id: str | int | None) -> int:
    """运势带来的农场幸运值修正（大吉 +1，凶 / 大凶 -1）。"""
    info = get_or_create_today_fortune(user_id)
    if not info:
        return 0
    return FARM_LUCKY_BONUS.get(str(info.get("fortune") or ""), 0)


def fish_fortune_tier(user_id: str | int | None) -> int:
    """今日运势对应的钓鱼幸运档位，无记录时先抽取并落盘。"""
    info = get_or_create_today_fortune(user_id)
    if not info:
        return NEUTRAL_FISH_FORTUNE_TIER
    return FISH_FORTUNE_TIER.get(
        str(info.get("fortune") or ""), NEUTRAL_FISH_FORTUNE_TIER
    )
