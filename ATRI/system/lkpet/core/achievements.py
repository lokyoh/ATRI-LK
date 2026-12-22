from typing import Any


def _load_achievements_config() -> dict[str, Any]:
    from ..config_loader import load_config

    return load_config("achievements")


def _skill_count(pet) -> int:
    skills = getattr(pet, "skills", None)
    if not isinstance(skills, dict):
        return 0
    ids: set[str] = set()
    for slot in ("active", "passive"):
        for skill_id in skills.get(slot) or []:
            text = str(skill_id or "").strip()
            if text:
                ids.add(text)
    return len(ids)


def _achievement_value(kind: str, reinc, pet) -> float | int | None:
    if kind == "reincarnations":
        return int(getattr(reinc, "total_cycles", 0) or 0)
    if kind == "level":
        return max(
            int(getattr(reinc, "best_level", 0) or 0),
            int(getattr(pet, "level", 0) or 0),
        )
    if kind == "age_days":
        return max(
            int(getattr(reinc, "best_age_days", 0) or 0),
            int(getattr(pet, "age_days", 0) or 0),
        )
    if kind == "affection":
        stats = getattr(pet, "stats", None)
        seen = 0
        if isinstance(stats, dict):
            try:
                seen = int(stats.get("max_affection", 0) or 0)
            except (TypeError, ValueError):
                seen = 0
        return max(seen, int(getattr(pet, "affection", 0) or 0))
    if kind == "skills":
        return _skill_count(pet)
    return None


def _condition_met(condition: dict[str, Any], reinc, pet) -> bool:
    kind = str(condition.get("type") or "").strip()
    value = _achievement_value(kind, reinc, pet)
    if value is None:
        return False
    try:
        need = float(condition.get("value", 0) or 0)
    except (TypeError, ValueError):
        return False
    return float(value) >= need


def evaluate_achievements(
    reinc,
    pet,
    config: dict[str, Any] | None = None,
) -> list[str]:
    cfg = config if config is not None else _load_achievements_config()
    table = cfg.get("achievements") if isinstance(cfg, dict) else None
    if not isinstance(table, dict):
        return []

    raw = getattr(reinc, "achievements_unlocked", None)
    unlocked = [str(item) for item in raw] if isinstance(raw, list) else []
    seen = set(unlocked)
    newly: list[str] = []

    for achievement_id, spec in table.items():
        aid = str(achievement_id)
        if aid in seen or not isinstance(spec, dict):
            continue
        condition = spec.get("condition")
        if not isinstance(condition, dict):
            continue
        if not _condition_met(condition, reinc, pet):
            continue
        unlocked.append(aid)
        seen.add(aid)
        newly.append(aid)
        try:
            points = int(spec.get("points", 0) or 0)
        except (TypeError, ValueError):
            points = 0
        if points:
            reinc.achievement_points = (
                int(getattr(reinc, "achievement_points", 0) or 0) + points
            )

    if newly:
        reinc.achievements_unlocked = unlocked
    return newly


def achievement_name(
    achievement_id: str,
    config: dict[str, Any] | None = None,
) -> str:
    cfg = config if config is not None else _load_achievements_config()
    table = cfg.get("achievements") if isinstance(cfg, dict) else None
    if not isinstance(table, dict):
        return str(achievement_id)
    spec = table.get(str(achievement_id))
    if not isinstance(spec, dict):
        return str(achievement_id)
    return str(spec.get("name") or achievement_id)
