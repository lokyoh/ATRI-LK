import asyncio


def test_agent_file_get_dir():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    result = asyncio.run(
        FunctionCallingManager.call(
            "get_dir_tree",
            data=FunctionCallingData(
                sender_id="",
                chat_id="",
                sender=None,
                data={
                    "dir": "errors",
                },
            ),
        )
    )
    assert result != "请提供正确的目录名。"


def test_agent_file_read_file():
    from ATRI.system.agent.agent.function_calling import (
        FunctionCallingData,
        FunctionCallingManager,
        register_function_calling,
    )

    register_function_calling()
    result: str = asyncio.run(
        FunctionCallingManager.call(
            "read_file",
            data=FunctionCallingData(
                sender_id="",
                chat_id="",
                sender=None,
                data={
                    "path": "./data/config/system/provider.yml",
                },
            ),
        )
    )
    assert result.startswith("拒绝访问")
