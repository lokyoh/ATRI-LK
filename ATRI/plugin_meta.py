import json
from typing import Any

from ATRI.dir import CONFIG_DIR
from ATRI.log import log

META_FILE = CONFIG_DIR / "plugin_meta.json"
EDITABLE_FIELDS = (
    "docs",
    "version",
    "author",
    "type",
    "short_desc",
    "icon",
    "links",
    "platforms",
    "requires",
    "requires_plugins",
)


def load_meta_overrides() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(META_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        log.warning(f"读取插件元数据覆盖失败：{e}")
        return {}
    if not isinstance(raw, dict):
        log.warning("插件元数据覆盖顶层必须是对象，已忽略")
        return {}
    return {
        str(name): dict(data) for name, data in raw.items() if isinstance(data, dict)
    }


def get_meta_override(name: str) -> dict[str, Any]:
    return dict(load_meta_overrides().get(name, {}))


def update_meta_override(name: str, values: dict[str, Any]) -> dict[str, Any]:
    overrides = load_meta_overrides()
    entry = overrides.setdefault(name, {})
    for key, value in values.items():
        if key not in EDITABLE_FIELDS or value is None:
            continue
        entry[key] = value
        if key == "requires":
            entry["framework"] = value
        elif key == "framework":
            entry["requires"] = value
    META_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = META_FILE.with_suffix(META_FILE.suffix + ".tmp")
    tmp.write_text(
        json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tmp.replace(META_FILE)
    return dict(entry)


def apply_meta_override(name: str, data: dict[str, Any]) -> dict[str, Any]:
    merged = dict(data)
    merged.update(get_meta_override(name))
    requires = merged.get("requires") or merged.get("framework")
    if requires:
        merged["requires"] = requires
        merged["framework"] = requires
    return merged
