"""日志 WS 信封序列化的回归用例。

此前 serve_publisher 重构时 _serialize（已返回 JSON 字符串）被外层再包了一层
json.dumps，前端解析后拿到字符串而非对象，页面显示转义的原始 JSON 文本。
本用例锁定「信封必须是单层 JSON、解析结果为对象」这一契约。
"""

import json

import pytest


@pytest.fixture
def serialize_fn():
    from ATRI.system.webapi.api.logs.logs import _serialize

    return _serialize


@pytest.fixture
def entry_cls():
    from ATRI.system.webapi.api.logs.log_manager import LogEntry

    return LogEntry


def test_serialize_envelope_is_single_layer_json(serialize_fn, entry_cls):
    from datetime import datetime

    entry = entry_cls(time=datetime.now(), level="INFO", text="hello")
    payload = serialize_fn(entry)

    # 信封本身必须是合法 JSON 字符串
    assert isinstance(payload, str)
    parsed = json.loads(payload)
    # 解析一层后必须是对象而非字符串（双重编码回归位）
    assert isinstance(parsed, dict)
    assert parsed["text"] == "hello"
    assert parsed["level"] == "INFO"
    assert parsed["boot"]
    assert isinstance(parsed["seq"], int)
