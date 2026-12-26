"""U11：长列表统一走 ``PageMessage`` 分页。"""

import asyncio
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def test_page_message_splits_into_pages(monkeypatch):
    from ATRI import message as msg_mod
    from ATRI.message import PageMessage

    sent: list[str] = []

    class FakeMatcher:
        @staticmethod
        async def send(m):
            sent.append(str(m))

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(msg_mod.asyncio, "sleep", no_sleep)
    items = [f"item{i}" for i in range(1, 46)]

    asyncio.run(PageMessage(items, header="h\n").send_message(FakeMatcher))

    assert len(sent) == 3
    assert "共:20/45" in sent[0]
    assert "共:40/45" in sent[1]
    assert "共:45/45" in sent[2]
    assert "item1" in sent[0]
    assert "item21" in sent[1]
    assert "item45" in sent[2]


@pytest.mark.parametrize(
    ("rel_path", "expected_calls"),
    [
        ("ATRI/system/plugin_store/__init__.py", 3),
        ("ATRI/system/manage/__init__.py", 3),
        ("ATRI/system/scheduler_admin/__init__.py", 1),
        ("ATRI/system/backup/__init__.py", 1),
        ("ATRI/system/lkpet/handlers/pet.py", 1),
    ],
)
def test_long_lists_are_wired_to_page_message(rel_path, expected_calls):
    source = (_ROOT / rel_path).read_text(encoding="utf-8")
    assert source.count("PageMessage(") >= expected_calls
