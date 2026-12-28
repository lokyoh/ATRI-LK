import pytest

from atrilk_test_kit import (
    COMPAT_MATRIX,
    DEFAULT_INIT_KWARGS,
    FRAMEWORK_MATRIX,
    assert_compatible,
    check_compatibility,
    compat,
    configure_nonebot,
    defaults,
    escape_text,
    group_message_event,
    private_message_event,
    pytest_plugin,
)


def test_group_message_event_builds_onebot_event():
    event = group_message_event(
        group_id=12345, user_id=67890, message="你好", to_me=True
    )

    assert event.message_type == "group"
    assert event.group_id == 12345
    assert event.user_id == 67890
    assert str(event.message) == "你好"
    assert str(event.original_message) == "你好"
    assert event.raw_message == "你好"
    assert event.to_me is True


def test_private_message_event_builds_onebot_event():
    event = private_message_event(user_id=111, message="hello")

    assert event.message_type == "private"
    assert event.sub_type == "friend"
    assert event.user_id == 111
    assert str(event.message) == "hello"
    assert event.self_id == 1


def test_escape_text_escapes_cq_characters():
    assert escape_text("a&b[c]d,e") == "a&amp;b&#91;c&#93;d&#44;e"
    assert escape_text("a,b", escape_comma=False) == "a,b"


class _Stash(dict):
    def __setitem__(self, key, value):
        super().__setitem__(key, value)


class _Config:
    def __init__(self):
        self.stash = _Stash()


def test_configure_nonebot_sets_default_and_keeps_custom(monkeypatch):
    from nonebug import NONEBOT_INIT_KWARGS

    config = _Config()
    assert configure_nonebot(config) == DEFAULT_INIT_KWARGS
    assert config.stash[NONEBOT_INIT_KWARGS] == DEFAULT_INIT_KWARGS

    custom = {"superusers": {"1"}, "command_start": {"/"}}
    config = _Config()
    config.stash[NONEBOT_INIT_KWARGS] = custom
    assert configure_nonebot(config) is custom
    assert config.stash[NONEBOT_INIT_KWARGS] == custom


def test_ensure_nonebot_initialized_is_idempotent(monkeypatch):
    import nonebot

    calls = []

    def fake_init(**kwargs):
        calls.append(kwargs)

    def fake_get_driver():
        if not calls:
            raise ValueError("not initialized")
        return object()

    monkeypatch.setattr(nonebot, "init", fake_init)
    monkeypatch.setattr(nonebot, "get_driver", fake_get_driver)

    defaults.ensure_nonebot_initialized({"superusers": {"1"}})
    defaults.ensure_nonebot_initialized({"superusers": {"2"}})

    assert calls == [{"superusers": {"1"}}]


def test_pytest_configure_and_fixtures_are_exposed(monkeypatch):
    from nonebug import NONEBOT_INIT_KWARGS

    config = _Config()
    inits = []
    monkeypatch.setattr(
        pytest_plugin,
        "ensure_nonebot_initialized",
        lambda kwargs=None: inits.append(dict(kwargs or {})),
    )

    pytest_plugin.pytest_configure(config)

    assert config.stash[NONEBOT_INIT_KWARGS] == DEFAULT_INIT_KWARGS
    assert inits == [DEFAULT_INIT_KWARGS]
    assert callable(pytest_plugin.atrilk_onebot_adapter)
    assert callable(pytest_plugin.atrilk_load_atri)


def test_compat_matrix_covers_runtime_dependencies_and_framework():
    distributions = {row.distribution: row for row in COMPAT_MATRIX}
    assert {
        "nonebot2",
        "nonebot-adapter-onebot",
        "pydantic",
        "nonebug",
        "pytest",
        "packaging",
    } <= set(distributions)
    assert all(row.specifier for row in COMPAT_MATRIX)
    assert FRAMEWORK_MATRIX and FRAMEWORK_MATRIX[0]["framework"] == "0.26.x"


def test_check_compatibility_reports_missing_and_out_of_range(monkeypatch):
    monkeypatch.setattr(
        compat,
        "installed_version",
        lambda name: "0.0.1"
        if name in ("nonebot2", "pytest")
        else ("" if name == "pydantic" else "1.0"),
    )

    problems = check_compatibility()

    assert any("nonebot2" in p and "兼容范围" in p for p in problems)
    assert any("pytest" in p and "兼容范围" in p for p in problems)
    assert any("缺少依赖 pydantic" in p for p in problems)


def test_assert_compatible_raises_when_problems_found(monkeypatch):
    monkeypatch.setattr(compat, "check_compatibility", lambda: ["bad env"])
    with pytest.raises(RuntimeError, match="bad env"):
        assert_compatible()


def test_check_compatibility_passes_in_current_test_environment():
    assert check_compatibility() == []
