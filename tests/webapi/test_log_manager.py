"""LogStorage（日志环形缓冲）的回归用例。

类通过 fixture 延迟导入：conftest 的 session fixture load_atri() 要先跑，
ATRI.system.webapi 包链（require("plugin_store") 等）在收集期还不可导入。
"""

from datetime import datetime

import pytest


@pytest.fixture
def entry_cls():
    from ATRI.system.webapi.api.logs.log_manager import LogEntry

    return LogEntry


@pytest.fixture
def storage_cls():
    from ATRI.system.webapi.api.logs.log_manager import LogStorage

    return LogStorage


def _entry(entry_cls, text: str, level: str = "INFO"):
    return entry_cls(time=datetime.now(), level=level, text=text)


class TestLogStorage:
    def test_seq_monotonic_and_notify_in_order(self, entry_cls, storage_cls):
        storage = storage_cls()
        seen: list[int] = []
        storage.listeners.add(lambda e: seen.append(e.seq))
        for i in range(3):
            storage.add(_entry(entry_cls, f"log-{i}"))
        assert seen == [1, 2, 3]
        assert storage.get_recent()[-1].seq == 3

    def test_capacity_evicts_oldest(self, entry_cls, storage_cls):
        storage = storage_cls(max_logs=5)
        for i in range(8):
            storage.add(_entry(entry_cls, f"log-{i}"))
        assert [e.text for e in storage.get_recent()] == [
            "log-3",
            "log-4",
            "log-5",
            "log-6",
            "log-7",
        ]

    def test_get_recent_since_resumes(self, entry_cls, storage_cls):
        storage = storage_cls()
        for i in range(8):
            storage.add(_entry(entry_cls, f"log-{i}"))
        assert [e.text for e in storage.get_recent(since=6)] == ["log-6", "log-7"]
        assert [e.text for e in storage.get_recent(since=7)] == ["log-7"]
        # since 超过当前最大 seq 时空列表
        assert storage.get_recent(since=99) == []

    def test_broken_listener_isolated(self, entry_cls, storage_cls):
        storage = storage_cls()
        seen: list[str] = []
        storage.listeners.add(lambda e: seen.append(e.text))

        def boom(entry):
            raise RuntimeError("listener crash")

        storage.listeners.add(boom)
        storage.add(_entry(entry_cls, "ok"))
        assert seen == ["ok"]

    def test_add_without_running_loop(self, entry_cls, storage_cls):
        storage = storage_cls(max_logs=3)
        seen: list[str] = []
        storage.listeners.add(lambda e: seen.append(e.text))
        # 无事件循环（如其他线程打日志）时 add 不炸，定时回收跳过、容量淘汰兜底
        for i in range(5):
            storage.add(_entry(entry_cls, f"n-{i}"))
        assert [e.text for e in storage.get_recent()] == ["n-2", "n-3", "n-4"]
