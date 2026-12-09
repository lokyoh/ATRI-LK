"""§11.4 回归：历史 `memery` 键的旧记录必须被迁移到 `memory`，且内容不丢。

走的是 `ATRI/system/lkchat` 的「查看记忆 / 删除记忆」同一条数据通路
（`get_user_info` → `user_info.memory` → `save_user_info`）。
"""

import json

import pytest

LEGACY_ID = "__legacy_memery_probe__"


def _row(user_id: str):
    from ATRI.system.agent.agent.database import user_table

    return user_table.select("DATA", f"ID='{user_id}'")


@pytest.fixture
def legacy_row():
    """写入一条只含旧键 `memery` 的 DATA 行，结束后清理。"""
    from ATRI.system.agent.agent.database import user_table

    user_table.delete((("ID",), (LEGACY_ID,)))
    payload = {
        "love": 77,
        "memery": ["旧记忆一：用户喜欢布丁", "旧记忆二：用户住在地球"],
        "profile": "旧档案",
    }
    user_table.insert("ID, DATA", (LEGACY_ID, json.dumps(payload, ensure_ascii=False)))
    try:
        yield payload
    finally:
        user_table.delete((("ID",), (LEGACY_ID,)))


def test_legacy_memery_key_migrates_to_memory(legacy_row):
    from ATRI.system.agent.agent.user import get_user_info

    # 磁盘上仍是旧键
    raw = json.loads(_row(LEGACY_ID)[0][0])
    assert "memery" in raw and "memory" not in raw

    user_info = get_user_info(LEGACY_ID)
    assert user_info.memory == legacy_row["memery"]
    assert user_info.love == 77
    assert user_info.profile == "旧档案"
    # 迁移只发生在读取时，不隐式改写旧记录
    assert "memery" in json.loads(_row(LEGACY_ID)[0][0])


def test_lkchat_show_and_delete_memory_workflow(legacy_row):
    """查看记忆读到旧内容；删除记忆后落盘为新键且剩余内容正确。"""
    from ATRI.system.agent.agent.user import get_user_info, save_user_info

    user_info = get_user_info(LEGACY_ID)
    # 「查看记忆」分支：len(mem)==0 才提示"暂时没有对你的记忆"
    assert len(user_info.memory) == 2

    # 「删除记忆 1」分支
    user_info.memory.pop(0)
    save_user_info(LEGACY_ID, user_info)

    saved = json.loads(_row(LEGACY_ID)[0][0])
    assert "memory" in saved and "memery" not in saved
    assert saved["memory"] == ["旧记忆二：用户住在地球"]
    assert get_user_info(LEGACY_ID).memory == ["旧记忆二：用户住在地球"]


def test_memory_key_wins_over_stale_memery():
    """同时存在两个键时以 `memory` 为准，迁移不覆盖新数据。"""
    from ATRI.system.agent.agent.user import User

    user = User.model_validate({"memory": ["新"], "memery": ["旧"]})
    assert user.memory == ["新"]


def test_empty_record_gets_fresh_user():
    from ATRI.system.agent.agent.database import user_table
    from ATRI.system.agent.agent.user import get_user_info

    user_table.delete((("ID",), (LEGACY_ID,)))
    try:
        user_info = get_user_info(LEGACY_ID)
        assert user_info.memory == []
        assert user_info.love == 50
        # 首次访问会落一条新记录（新键）
        saved = json.loads(_row(LEGACY_ID)[0][0])
        assert saved["memory"] == [] and "memery" not in saved
    finally:
        user_table.delete((("ID",), (LEGACY_ID,)))
