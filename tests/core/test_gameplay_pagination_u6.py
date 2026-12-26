"""U6：lkpet 列表使用 PageMessage 分页。"""

from __future__ import annotations

import asyncio


def test_lkpet_send_paged_uses_page_message(monkeypatch):
    from ATRI import message as msg_mod
    from ATRI.system.lkpet.handlers import pet

    sent: list[str] = []

    class FakeMatcher:
        @staticmethod
        async def send(m):
            sent.append(str(m))

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(msg_mod.asyncio, "sleep", no_sleep)
    entries = [(str(1000 + i), f"宠物{i}") for i in range(1, 26)]

    asyncio.run(pet._send_paged(FakeMatcher, "测试列表", entries))

    assert len(sent) == 2
    assert "测试列表" in sent[0]
    assert "1.宠物1:1001" in sent[0]
    assert "20.宠物20:1020" in sent[0]
    assert "21.宠物21:1021" in sent[1]
    assert "21.宠物21:1021" not in sent[0]
    assert "20/25" in sent[0]
    assert "25/25" in sent[1]
