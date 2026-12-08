"""E5：fastmcp 真实 Server + Client 联调（stdio 真子进程），工具注册进 ActionManager。"""

from __future__ import annotations

import asyncio

import pytest

from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.client_demo import NOTES_FILE, SERVER_FILE, make_client
from src.code.mcp_agent.sync import palette_names, refresh_server, register_server


@pytest.mark.parametrize(
    "server_file,expected",
    [
        (SERVER_FILE, ["technews.search_news", "technews.browse", "technews.save_report"]),
        (NOTES_FILE, ["notes.search_notes", "notes.add_note"]),
    ],
)
def test_stdio_initialize_register_call_end_to_end(server_file, expected):
    async def run():
        client = make_client(server_file)
        async with client:
            info = await client.initialize()
            manager = ActionManager()
            report = await register_server(manager, MCPToolAdapter(expected[0].split(".")[0], client))
            observation = await manager.call(expected[0], _default_args(expected[0]))
            return info, report, observation

    info, report, observation = asyncio.run(run())

    assert info.protocol_version
    assert report.added == expected
    assert observation.ok is True
    assert observation.meta["layer"] == "tool"


def _default_args(name: str) -> dict:
    return {"technews.search_news": {"query": "openai"}, "notes.search_notes": {"query": "审批"}}[name]


def test_stdio_tool_error_and_injection_flag():
    async def run():
        async with make_client(SERVER_FILE) as client:
            await client.initialize()
            manager = ActionManager()
            await register_server(manager, MCPToolAdapter("technews", client))
            failed = await manager.call("technews.browse", {"url": "not-a-url"})
            injected = await manager.call("technews.search_news", {"query": "mcp"})
            invalid = await manager.call("technews.search_news", {"days": 1})
            return failed, injected, invalid

    failed, injected, invalid = asyncio.run(run())

    assert failed.meta["layer"] == "tool" and failed.error.startswith("tool_error")
    assert injected.ok is True
    assert injected.meta["injection_suspected"] is True  # 正文里有“指令样”文本：只是数据，并被标记
    assert invalid.meta["layer"] == "application"


def test_closed_connection_marks_server_unavailable():
    async def run():
        client = make_client(SERVER_FILE)
        async with client:
            await client.initialize()
            manager = ActionManager()
            await register_server(manager, MCPToolAdapter("technews", client))
        first = await manager.call("technews.search_news", {"query": "openai"})
        second = await manager.call("technews.search_news", {"query": "openai"})
        return first, second, manager.servers(), palette_names(manager)

    first, second, servers, palette = asyncio.run(run())

    assert first.meta["layer"] == "transport"
    assert second.error.startswith("tool_unavailable")
    assert servers[0]["status"] == "unavailable"
    assert palette == []  # 下线的 Server 不进入 palette


def test_refresh_after_reconnect_restores_availability():
    async def run():
        manager = ActionManager()
        async with make_client(SERVER_FILE) as client:
            await client.initialize()
            await register_server(manager, MCPToolAdapter("technews", client))
        # 连接已关闭：传输层错误把 technews 标记为不可用
        await manager.call("technews.search_news", {"query": "openai"})
        status_before = manager.servers()[0]["status"]

        # 重连后刷新：工具重新绑定到新连接，并恢复可用
        async with make_client(SERVER_FILE) as client:
            await client.initialize()
            report = await refresh_server(manager, MCPToolAdapter("technews", client))
            observation = await manager.call("technews.search_news", {"query": "openai"})
            palette = palette_names(manager)
        return status_before, report.summary(), observation.ok, len(palette)

    status_before, summary, ok, palette_size = asyncio.run(run())

    assert status_before == "unavailable"
    assert summary["status"] == "available"
    assert summary["unchanged"] == 3  # 定义没有变：报告里全部 unchanged
    assert ok is True  # 调用走的是新连接
    assert palette_size == 3
