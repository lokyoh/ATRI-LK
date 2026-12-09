"""插件商店测试的公共前置。

``state`` 里几个缓存是模块级可变状态（meta / 失败冷却 / 更新检查 / 安装锁），
用例之间会互相污染：上个用例把某个仓库标成「刚失败」，下个用例就会跳过请求，
断言「应该请求过一次」直接落空。每个用例开始前清空。
"""

import pytest


@pytest.fixture(autouse=True)
def _reset_plugin_store_caches(monkeypatch):
    from ATRI.system.plugin_store import state

    monkeypatch.setattr(state, "_meta_cache", {})
    monkeypatch.setattr(state, "_meta_failures", {})
    monkeypatch.setattr(state, "_update_cache", {})
    monkeypatch.setattr(state, "_install_locks", {})
    monkeypatch.setattr(state, "_install_gate", None)
    monkeypatch.setattr(state, "_tree_cache", {})
