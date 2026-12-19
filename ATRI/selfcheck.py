import asyncio
import contextlib
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DB_PATH = Path("data") / "sql" / "ATRI.sqlite3"
MIN_PYTHON = (3, 12)
MIN_FREE_GB = 1.0


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    hint: str = ""
    skipped: bool = False


def check_python(version_info=None) -> CheckResult:
    vi = version_info or sys.version_info
    ok = (vi[0], vi[1]) >= MIN_PYTHON
    detail = f"{vi[0]}.{vi[1]}.{vi[2]}（要求 ≥ {MIN_PYTHON[0]}.{MIN_PYTHON[1]}）"
    return CheckResult(
        "Python",
        ok,
        detail,
        "" if ok else f"安装 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 或更高版本",
    )


def check_git() -> CheckResult:
    git = shutil.which("git")
    if not git:
        return CheckResult(
            "git", False, "未找到 git", "安装 git 并加入 PATH（版本检查与 /更新 需要）"
        )
    try:
        proc = subprocess.run(
            [git, "--version"], capture_output=True, text=True, timeout=5
        )
    except Exception as exc:
        return CheckResult(
            "git", False, f"git 无法执行：{type(exc).__name__}", "检查 git 安装"
        )
    if proc.returncode != 0:
        return CheckResult("git", False, "git --version 执行失败", "检查 git 安装")
    return CheckResult("git", True, proc.stdout.strip())


def check_database(db_path: Path = DB_PATH) -> CheckResult:
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        if db_path.exists():
            with open(db_path, "ab"):
                pass
            size_kb = db_path.stat().st_size / 1024
            return CheckResult("数据库", True, f"{db_path} 可写（{size_kb:.0f} KB）")
        probe = db_path.parent / ".selfcheck_write"
        with open(probe, "wb"):
            pass
        probe.unlink(missing_ok=True)
        return CheckResult("数据库", True, f"{db_path.parent} 可写（数据库尚未创建）")
    except OSError as exc:
        return CheckResult(
            "数据库",
            False,
            f"{db_path} 不可写：{exc.strerror or exc}",
            "检查 data/sql 目录权限",
        )


def check_disk(path: str | Path = ".", min_free_gb: float = MIN_FREE_GB) -> CheckResult:
    try:
        usage = shutil.disk_usage(path)
    except OSError as exc:
        return CheckResult("磁盘", False, f"读不到磁盘信息：{exc.strerror or exc}")
    free_gb = usage.free / 1024**3
    used_pct = usage.used / usage.total * 100 if usage.total else 0
    ok = free_gb >= min_free_gb
    return CheckResult(
        "磁盘",
        ok,
        f"剩余 {free_gb:.1f} GB（已用 {used_pct:.0f}%）",
        "" if ok else f"至少保留 {min_free_gb:g} GB 可用空间",
    )


def check_port(host: str, port: int) -> CheckResult:
    bind_host = host or "0.0.0.0"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.bind((bind_host, port))
        except OSError:
            pass
        else:
            return CheckResult("端口", True, f"{bind_host}:{port} 可绑定")
    try:
        import psutil

        owners = []
        for conn in psutil.net_connections(kind="inet"):
            lport = getattr(conn, "lport", None)
            if lport is None and conn.laddr:
                lport = conn.laddr[1]
            if lport == port and conn.status == psutil.CONN_LISTEN:
                owners.append(conn.pid)
        if os.getpid() in owners:
            return CheckResult("端口", True, f"{bind_host}:{port} 正被当前进程监听")
    except Exception:
        pass
    return CheckResult(
        "端口",
        False,
        f"{bind_host}:{port} 已被占用",
        "换一个 BotConfig.port 或停止占用它的进程",
    )


def check_port_from_config() -> CheckResult:
    try:
        from ATRI import conf

        host = conf.BotConfig.host
        port = int(conf.BotConfig.port)
    except Exception as exc:
        return CheckResult(
            "端口", True, f"读不到 BotConfig（{type(exc).__name__}）", skipped=True
        )
    return check_port(host, port)


async def check_browser() -> CheckResult:
    try:
        from playwright.async_api import async_playwright
    except Exception as exc:
        return CheckResult(
            "浏览器",
            False,
            f"playwright 未安装：{type(exc).__name__}",
            "执行 poetry install 后重试",
        )
    try:
        from ATRI import conf

        kind = conf.BrowsConfig.browser
        channel = conf.BrowsConfig.browser_channel
        proxy = conf.BrowsConfig.proxy_host
    except Exception:
        kind, channel, proxy = "chromium", "", ""
    pw = None
    try:
        pw = await async_playwright().start()
        launcher = pw.firefox if kind == "firefox" else pw.chromium
        kwargs: dict = {}
        if channel:
            kwargs["channel"] = channel
        if proxy:
            kwargs["proxy"] = {"server": proxy}
        browser = await launcher.launch(**kwargs)
        await browser.close()
        return CheckResult("浏览器", True, f"{kind} 可启动")
    except Exception as exc:
        target = "firefox" if kind == "firefox" else "chromium"
        return CheckResult(
            "浏览器",
            False,
            f"{kind} 启动失败：{type(exc).__name__}",
            f"执行 playwright install {target} 后重试",
        )
    finally:
        if pw is not None:
            with contextlib.suppress(Exception):
                await pw.stop()


def check_models() -> CheckResult:
    try:
        from ATRI.system.agent.agent.model_health import health_snapshot

        snapshot = health_snapshot()
    except Exception as exc:
        return CheckResult(
            "模型槽位",
            True,
            f"未初始化（{type(exc).__name__}），启动后用 /自检 查看",
            skipped=True,
        )
    groups = snapshot.get("groups") or []
    items = [item for group in groups for item in group.get("items", [])]
    ok_count = sum(1 for item in items if item.get("ok"))
    if not snapshot.get("ok"):
        missing = "、".join(snapshot.get("missingRequired") or [])
        return CheckResult(
            "模型槽位",
            False,
            f"缺少必需模型：{missing}",
            "到 WebUI 的「AI模型设置」为对应使用点选择模型",
        )
    return CheckResult(
        "模型槽位", True, f"必需模型齐全（{ok_count}/{len(items)} 可用）"
    )


async def run_checks() -> list[CheckResult]:
    return [
        check_python(),
        check_git(),
        await check_browser(),
        check_database(),
        check_disk(),
        check_port_from_config(),
        check_models(),
    ]


def format_results(results: list[CheckResult], *, emoji: bool = True) -> str:
    if emoji:
        ok_icon, fail_icon, skip_icon = "✅", "❌", "⏭"
    else:
        ok_icon, fail_icon, skip_icon = "[OK]", "[FAIL]", "[SKIP]"
    lines = []
    for result in results:
        if result.skipped:
            icon = skip_icon
        elif result.ok:
            icon = ok_icon
        else:
            icon = fail_icon
        line = f"{icon} {result.name}：{result.detail}"
        if not result.ok and not result.skipped and result.hint:
            line += f"\n   → {result.hint}"
        lines.append(line)
    return "\n".join(lines)


def run_cli() -> int:
    results = asyncio.run(run_checks())
    print(format_results(results, emoji=False))
    return 0 if all(r.ok or r.skipped for r in results) else 1
