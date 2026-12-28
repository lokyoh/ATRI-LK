# atrilk-test-kit

ATRI-LK 插件测试辅助包，把主仓测试里长期使用的 OneBot v11 假事件工厂、NoneBot
初始化参数与 pytest 夹具整理成可独立安装的包。

## 兼容矩阵

| 测试辅助包 | ATRI-LK | Python | nonebot2 | nonebot-adapter-onebot | nonebug | pytest |
|---|---|---|---|---|---|---|
| 0.1.x | 0.26.x | 3.12 | >=2.5,<3 | >=2.4.6,<3 | >=0.4.4,<0.5 | >=8,<10 |

运行时可用 `atrilk_test_kit.check_compatibility()` 检查当前环境，或调用
`assert_compatible()` 在测试会话开始时显式失败。

## 安装

在插件测试项目的开发依赖里添加：

```bash
pip install -e /path/to/ATRI-LK/atrilk_test_kit
# 或等包发布后：pip install atrilk-test-kit
```

## 使用

```python
from atrilk_test_kit import group_message_event, private_message_event

event = group_message_event(group_id=12345, user_id=67890, message="hello")
```

安装后包会通过 `pytest11` 自动注册：

- 默认写入 `superusers={"2000000002"}`、`command_start={""}`，并提前初始化
  NoneBot，避免收集期导入插件包时 `get_driver()` 报错；已有自定义配置时保留用户值。
- `atrilk_onebot_adapter`：注册 OneBot v11 适配器。
- `atrilk_load_atri`：注册适配器并调用 `ATRI.load.load_atri()`，供集成型插件测试使用。

如需手动配置（例如不使用 entry point）：

```python
# tests/conftest.py
import pytest
from atrilk_test_kit import configure_nonebot, ensure_nonebot_initialized

def pytest_configure(config: pytest.Config):
    configure_nonebot(config)
    ensure_nonebot_initialized()
```

## 说明

- 事件工厂基于 pydantic 构造假的 OneBot v11 群聊/私聊消息事件，字段默认可直接用于
  匹配器、鉴权与 Service 钩子测试。
- 包不导入 `ATRI` 业务模块；只有 `atrilk_load_atri` 夹具在调用时才导入主仓。
- `nonebug` 提供的 `nonebug_init`、`app` 等夹具仍来自 nonebug 自身，本包不重复实现。
