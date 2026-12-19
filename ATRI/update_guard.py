import contextlib
import json
import subprocess
import time
from pathlib import Path

ROLLBACK_FILE = Path("data") / "update_rollback.json"


def record_rollback(
    previous: str,
    branch: str = "",
    *,
    target: str = "",
    backup: str = "",
) -> None:
    """记录更新前状态，供下次启动失败时回滚。"""
    if not previous:
        return
    data = {
        "previous": previous,
        "branch": branch,
        "target": target,
        "backup": backup,
        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
    }
    try:
        ROLLBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
        ROLLBACK_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def read_rollback() -> dict | None:
    try:
        data = json.loads(ROLLBACK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def clear_rollback() -> None:
    with contextlib.suppress(OSError):
        ROLLBACK_FILE.unlink(missing_ok=True)


def attempt_rollback() -> dict | None:
    """启动失败时回滚到更新前提交；没有标记或回滚失败返回 None。

    只用标准库与 subprocess：这个方法会在 ``ATRI`` 包初始化中途
    （config.yml 校验失败）被调用，此时导入 ATRI.log 等模块会撞上半初始化状态。
    """
    state = read_rollback()
    if not state:
        return None
    previous = str(state.get("previous") or "")
    branch = str(state.get("branch") or "")
    if not previous:
        return None
    try:
        if branch:
            subprocess.run(
                ["git", "checkout", branch],
                capture_output=True,
                text=True,
                timeout=60,
            )
        proc = subprocess.run(
            ["git", "reset", "--hard", previous],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    clear_rollback()
    return state
