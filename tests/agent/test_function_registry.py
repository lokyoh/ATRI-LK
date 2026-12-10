"""功能注册清单的完整性：漏加一个类，工具就会静默消失。"""

from __future__ import annotations

import importlib
import pkgutil

from ATRI.system.agent.agent import functions as functions_pkg
from ATRI.system.agent.agent.function_calling import (
    FunctionCalling,
    FunctionCallingManager,
)
from ATRI.system.agent.agent.functions import FUNCTION_CALLINGS


def _discovered() -> set[type[FunctionCalling]]:
    found: set[type[FunctionCalling]] = set()
    for info in pkgutil.iter_modules(functions_pkg.__path__):
        module = importlib.import_module(f"{functions_pkg.__name__}.{info.name}")
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, FunctionCalling)
                and obj is not FunctionCalling
                and obj.__module__ == module.__name__
            ):
                found.add(obj)
    return found


def test_tuple_covers_every_module_class():
    assert _discovered() == set(FUNCTION_CALLINGS)


def test_names_are_unique():
    names = [item.function_name for item in FUNCTION_CALLINGS]
    assert len(names) == len(set(names))


def test_all_registered_on_boot():
    for item in FUNCTION_CALLINGS:
        assert item.function_name in FunctionCallingManager.function_calling
