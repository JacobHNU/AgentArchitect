"""08 课：Server 声明与执行测试（进程内连接，不起子进程）。"""

from __future__ import annotations

import asyncio

from fastmcp import Client
from fastmcp.exceptions import ToolError

from src.code.mcp_intelligence.server import mcp


def _run(coro):
    return asyncio.run(coro)


def test_server_declares_two_tools():
    async def run():
        async with Client(mcp) as client:
            tools = await client.list_tools()
            return sorted(tool.name for tool in tools)

    assert _run(run()) == ["browse", "search_news"]


def test_tool_schema_has_description_and_required():
    async def run():
        async with Client(mcp) as client:
            tools = await client.list_tools()
            return {tool.name: tool for tool in tools}

    tools = _run(run())
    search = tools["search_news"]
    assert "搜索" in (search.description or "")
    assert search.input_schema["required"] == ["query"]


def test_search_news_returns_matches():
    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool("search_news", {"query": "openai"})
            return result.data

    data = _run(run())
    assert data["query"] == "openai"
    assert data["items"] and "GPT-5.2" in data["items"][0]["title"]


def test_browse_rejects_non_http_url_with_tool_error():
    async def run():
        async with Client(mcp) as client:
            try:
                await client.call_tool("browse", {"url": "not-a-url"})
                return None
            except ToolError as exc:
                return str(exc)

    error = _run(run())
    assert error and "非法 URL" in error
