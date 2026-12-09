"""容器启动脚本：按锁文件指纹对齐依赖。

为什么单独测：这是容器部署里**唯一**装依赖的地方。更新插件在容器内一律不动
代码与依赖，所以「宿主机 git pull 之后容器能自己补上依赖」全靠这段逻辑。
"""

import importlib.util
from pathlib import Path

import pytest


def _load():
    """按路径加载 scripts/docker_entrypoint.py（它不是包的一部分）。"""
    # parents[0]=core, [1]=tests, [2]=仓库根
    path = Path(__file__).resolve().parents[2] / "scripts" / "docker_entrypoint.py"
    spec = importlib.util.spec_from_file_location("docker_entrypoint", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def ep(tmp_path, monkeypatch):
    """把 app / venv / tool 目录都指到临时目录。"""
    module = _load()
    app = tmp_path / "app"
    app.mkdir()
    (app / "pyproject.toml").write_text("[tool.poetry]\n", encoding="utf-8")
    (app / "poetry.lock").write_text('lock-version = "2.1"\n', encoding="utf-8")

    monkeypatch.setenv("ATRI_APP_DIR", str(app))
    monkeypatch.setenv("ATRI_VENV_DIR", str(app / "venv"))
    monkeypatch.setenv("ATRI_POETRY_TOOL", str(tmp_path / "tool"))
    monkeypatch.setenv("ATRI_POETRY_BOOTSTRAP", str(tmp_path / "bootstrap"))
    monkeypatch.delenv("ATRI_SKIP_DEP_SYNC", raising=False)
    return module


def _fake_python(venv: Path) -> Path:
    python = venv / (
        "Scripts/python.exe" if __import__("os").name == "nt" else "bin/python"
    )
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    return python


# ------------------------------------------------------------ 指纹


def test_fingerprint_is_stable(ep):
    assert ep.lock_fingerprint() == ep.lock_fingerprint()


def test_fingerprint_changes_with_lock(ep):
    before = ep.lock_fingerprint()
    (ep.app_dir() / "poetry.lock").write_text(
        'lock-version = "2.1"\n# changed\n', encoding="utf-8"
    )
    assert ep.lock_fingerprint() != before


def test_fingerprint_includes_poetry_version(ep, monkeypatch):
    before = ep.lock_fingerprint()
    monkeypatch.setattr(ep, "POETRY_SPEC", "poetry==9.9.9")
    assert ep.lock_fingerprint() != before


def test_fingerprint_empty_without_lock(ep):
    (ep.app_dir() / "poetry.lock").unlink()
    assert ep.lock_fingerprint() == ""


# ------------------------------------------------------- 是否需要安装


def test_sync_skips_when_marker_matches(ep, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return 0

    _fake_python(ep.venv_dir())
    ep.write_marker(ep.lock_fingerprint())
    monkeypatch.setattr(ep, "run", fake_run)

    assert ep.sync_deps() is True
    assert calls == [], "指纹一致就不该执行任何安装"


def test_sync_installs_when_marker_differs(ep, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return 0

    _fake_python(ep.venv_dir())
    ep.write_marker("old-fingerprint")
    monkeypatch.setattr(ep, "run", fake_run)
    monkeypatch.setattr(ep, "find_poetry", lambda: "/opt/poetry-tool/bin/poetry")

    assert ep.sync_deps() is True
    assert any("install" in call for call in calls)
    assert ep.read_marker() == ep.lock_fingerprint(), "装完要记下指纹"


def test_sync_failure_keeps_old_marker(ep, monkeypatch):
    _fake_python(ep.venv_dir())
    ep.write_marker("old-fingerprint")
    monkeypatch.setattr(ep, "run", lambda cmd, **kwargs: 1)
    monkeypatch.setattr(ep, "find_poetry", lambda: "/opt/poetry-tool/bin/poetry")

    assert ep.sync_deps() is False
    assert ep.read_marker() == "old-fingerprint", "失败时不能记成已对齐"


def test_sync_respects_skip_switch(ep, monkeypatch):
    calls = []
    monkeypatch.setenv("ATRI_SKIP_DEP_SYNC", "1")
    monkeypatch.setattr(ep, "run", lambda cmd, **kwargs: calls.append(cmd) or 1)

    assert ep.sync_deps() is True
    assert calls == []


def test_sync_skips_without_lock_files(ep, monkeypatch):
    (ep.app_dir() / "poetry.lock").unlink()
    monkeypatch.setattr(ep, "run", lambda cmd, **kwargs: pytest.fail("不该安装"))

    assert ep.sync_deps() is True


def test_sync_creates_missing_venv(ep, monkeypatch):
    created = []

    def fake_run(cmd, **kwargs):
        created.append(list(cmd))
        if "venv" in cmd:
            _fake_python(ep.venv_dir())
        return 0

    monkeypatch.setattr(ep, "run", fake_run)
    monkeypatch.setattr(ep, "find_poetry", lambda: "/opt/poetry-tool/bin/poetry")

    assert ep.sync_deps() is True
    assert any("venv" in cmd for cmd in created), "依赖卷为空时要先把 venv 建出来"


# --------------------------------------------------------- 找 poetry


def test_find_poetry_prefers_image_copy(ep):
    tool = ep._exe(ep.tool_dir(), "poetry")
    tool.parent.mkdir(parents=True, exist_ok=True)
    tool.write_text("", encoding="utf-8")

    assert ep.find_poetry() == str(tool)


def test_find_poetry_falls_back_to_bootstrap_dir(ep):
    boot = ep._exe(ep.bootstrap_dir(), "poetry")
    boot.parent.mkdir(parents=True, exist_ok=True)
    boot.write_text("", encoding="utf-8")

    assert ep.find_poetry() == str(boot)


def test_find_poetry_uses_path_last(ep, monkeypatch):
    monkeypatch.setattr(ep.shutil, "which", lambda _: "/usr/bin/poetry")

    assert ep.find_poetry() == "/usr/bin/poetry"


def test_poetry_env_points_at_dependency_volume(ep):
    env = ep.poetry_env()

    assert env["VIRTUAL_ENV"] == str(ep.venv_dir())
    assert str(ep._bin_dir(ep.venv_dir())) in env["PATH"]


# ------------------------------------------------------------- 启动


def test_launch_uses_venv_interpreter(ep):
    _fake_python(ep.venv_dir())

    command = ep._launch_command(["python", "main.py"])

    assert command[0] == str(ep.venv_python())
    assert command[1] == "main.py"


def test_launch_defaults_to_main_script(ep):
    _fake_python(ep.venv_dir())

    assert ep._launch_command([])[1] == "main.py"


def test_launch_keeps_extra_args(ep):
    _fake_python(ep.venv_dir())

    assert ep._launch_command(["python", "main.py", "--debug"])[1:] == [
        "main.py",
        "--debug",
    ]


# ------------------------------------------------------- 构建期打指纹


def test_mark_only_writes_marker_without_installing(ep, monkeypatch):
    monkeypatch.setattr(ep, "run", lambda cmd, **kwargs: pytest.fail("不该安装"))

    assert ep.main(["--mark-only"]) == 0
    assert ep.read_marker() == ep.lock_fingerprint()


def test_mark_only_fails_without_lock_files(ep, monkeypatch):
    (ep.app_dir() / "pyproject.toml").unlink()

    assert ep.main(["--mark-only"]) == 1


def test_check_command_reports_state(ep, capsys):
    _fake_python(ep.venv_dir())
    ep.write_marker(ep.lock_fingerprint())

    assert ep.main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "synced=True" in out


# --------------------------------------- 镜像只带运行环境，代码必须挂进来


def test_code_present_needs_main_and_pyproject(ep):
    assert ep.app_code_present() is False, "只有依赖清单不算挂上了代码"

    (ep.app_dir() / "main.py").write_text("", encoding="utf-8")

    assert ep.app_code_present() is True


def test_missing_code_explains_mount(ep, capsys, monkeypatch):
    """没挂代码时直接说清楚，别让它跑到 import 才炸。"""
    monkeypatch.setattr(ep, "run", lambda cmd, **kwargs: pytest.fail("不该安装或启动"))

    assert ep.main([]) == 1
    out = capsys.readouterr().out
    assert "运行环境" in out
    assert "挂载" in out


# -------------------------------------- 虚拟环境不在挂载目录里


def test_default_venv_lives_outside_app_dir(monkeypatch):
    """依赖放 /opt/atri-venv：/app 被宿主机仓库整个挂载，放里面会被遮住。"""
    ep = _load()
    for key in ("ATRI_APP_DIR", "ATRI_VENV_DIR"):
        monkeypatch.delenv(key, raising=False)

    assert ep.app_dir() == Path("/app")
    assert ep.venv_dir() == Path("/opt/atri-venv")
    assert not str(ep.venv_dir()).startswith(str(ep.app_dir()))
