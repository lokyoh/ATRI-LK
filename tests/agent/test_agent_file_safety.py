import pytest


@pytest.fixture
def reader():
    from ATRI.system.agent.agent.file import reader as module

    return module


@pytest.fixture
def allow_tmp(reader, tmp_path, monkeypatch):
    monkeypatch.setattr(reader, "ALLOWED_ROOTS", [tmp_path])
    return tmp_path


@pytest.mark.parametrize(
    "name",
    [".env", ".env.prod", ".env.staging", ".env.local.bak", ".envrc"],
)
def test_env_family_rejected(reader, allow_tmp, name):
    safe, reason = reader.is_path_safe(allow_tmp / name)

    assert not safe
    assert "敏感文件" in reason


@pytest.mark.parametrize("name", ["main.py", "notes.md", "data.json", "app.toml"])
def test_normal_files_allowed(reader, allow_tmp, name):
    safe, reason = reader.is_path_safe(allow_tmp / name)

    assert safe, reason


def test_read_file_rejects_env_prod_even_if_missing(reader, allow_tmp):
    result = reader.read_file(str(allow_tmp / ".env.prod"))

    assert result.startswith("拒绝访问")
