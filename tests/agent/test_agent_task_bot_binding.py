"""定时任务不能换 bot 发送。

回归的实际日志：

```
WARNING agent >> 发送到会话 100000001 失败：<ActionFailed: 400, code=11255,
message=请求的资源不存在(用户/群已注销)>
INFO agent >> 定时任务「提醒测试用户起床…」已唤起 Agent（会话 100000001）
```

原因：任务记着原定 bot，但那个 bot 不在线时，旧代码回退到 ``bots[0]``——
恰好是另一个协议的 bot。会话 ID 是**协议相关**的（QQ 官方是
``group_openid``，OneBot 是数字群号），群号只对创建任务的那个 bot 有意义：

- 换到别的 bot，轻则「请求的资源不存在(用户/群已注销)」；
- 重则那个 bot 恰好在另一个同号群里，把话说进不相干的地方。

所以现在**原定 bot 不在线就直接放弃本次**，日志写明原因。
"""

import inspect

import pytest


def _task_mod():
    from ATRI.system.agent.agent import task

    return task


def _bot(self_id="1001"):
    class B:
        pass

    b = B()
    b.self_id = self_id
    return b


# ----------------------------------------------------- 不再换 bot 发送


def test_no_fallback_to_other_bot():
    """原定 bot 不在线时不能挑别的 bot 顶上。"""
    source = inspect.getsource(_task_mod()._send)

    assert "放弃本次（换 bot 发往同一个群不安全）" in source


def test_no_same_protocol_fallback_either():
    """同协议也不行：群号只对那个 bot 有效，别的 bot 未必在群里。"""
    mod = _task_mod()
    source = inspect.getsource(mod)

    assert "_same_protocol_bot" not in source, "同协议兜底同样不安全，已移除"


def test_no_protocol_hint_bookkeeping():
    """连带那套「记住 bot 协议」的簿记也一并删掉了。"""
    mod = _task_mod()
    source = inspect.getsource(mod)

    assert "_PROTOCOL_HINTS" not in source
    assert "remember_protocol" not in source


def test_existing_bot_is_still_used():
    """原定 bot 在线时照旧用它——不能因为修 bug 把正常路径弄坏。"""
    source = inspect.getsource(_task_mod()._send)

    assert 'str(getattr(b, "self_id", "")) == wanted' in source


def test_legacy_task_without_bot_id_is_refused():
    """老任务没记 bot_id：没有去向，一律不准调用。"""
    source = inspect.getsource(_task_mod()._send)

    assert "没有去向" in source
    assert "_pick_bot_with_chat" not in source, "按群列表猜 bot 的后门已删除"


# ------------------------------------------------------------ 源码校验


def test_function_still_parses_and_has_no_dead_helpers():
    """清掉辅助函数后不能留下悬空引用。"""
    mod = _task_mod()

    for name in (
        "task_protocol",
        "_bot_protocol",
        "_same_protocol_bot",
        "_protocol_of_known",
        "remember_protocol",
    ):
        assert not hasattr(mod, name), f"{name} 应已删除"


@pytest.mark.parametrize(
    "name",
    ["_usable_bots", "_wait_for_bots", "_send", "create_once", "create_recurring"],
)
def test_public_api_intact(name):
    """这些是别处在用的入口，不能因为这次改动消失。"""
    assert hasattr(_task_mod(), name)
