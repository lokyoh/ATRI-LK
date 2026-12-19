"""U12：插件商店的破坏性操作必须二次确认。"""

import ast
from pathlib import Path

import pytest

_DESTRUCTIVE = ["add", "remove", "update_all", "reload"]


def _store_source() -> Path:
    import ATRI.system.plugin_store as pkg

    return Path(pkg.__path__[0]) / "__init__.py"


def _decorators() -> list[str]:
    tree = ast.parse(_store_source().read_text(encoding="utf-8"))
    result: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            result.extend(ast.unparse(dec) for dec in node.decorator_list)
    return result


@pytest.mark.parametrize("matcher", _DESTRUCTIVE)
def test_destructive_command_asks_for_confirmation(matcher):
    """每个破坏性命令都要有 ``got("att", ...)`` 这一步。"""
    asks = [
        dec
        for dec in _decorators()
        if dec.startswith(f"{matcher}.got(") and ("'att'" in dec or '"att"' in dec)
    ]
    assert asks, f"{matcher} 没有二次确认"


def test_confirmed_accepts_only_yes():
    from ATRI.system import plugin_store

    assert plugin_store._confirmed("y")
    assert plugin_store._confirmed(" Y ")
    assert plugin_store._confirmed("是")
    assert not plugin_store._confirmed("n")
    assert not plugin_store._confirmed("")
    assert not plugin_store._confirmed("算了")
