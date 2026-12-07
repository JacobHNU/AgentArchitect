"""08 课：stdio 真子进程端到端——initialize → tools/list → tools/call。"""

from __future__ import annotations

import asyncio

import pytest

from src.code.mcp_intelligence.client import (
    call_tool,
    initialize,
    list_tool_infos,
    make_client,
)


def test_stdio_loop_end_to_end():
    async def run():
        async with make_client() as client:
            info = await initialize(client)
            infos = await list_tool_infos(client)
            names = [item["name"] for item in infos]
            ok = await call_tool(client, "search_news", {"query": "rust"}, names)
            return info, names, ok

    info, names, ok = asyncio.run(run())

    assert info["server_name"] == "Tech Intelligence"
    assert info["protocol_version"]
    assert sorted(names) == ["browse", "search_news"]
    assert ok.ok is True
    assert ok.data["query"] == "rust"
    assert ok.data["items"]


def test_stdio_tool_failure_converges_to_observation():
    async def run():
        async with make_client() as client:
            await initialize(client)
            names = [item["name"] for item in await list_tool_infos(client)]
            return await call_tool(client, "browse", {"url": "not-a-url"}, names)

    observation = asyncio.run(run())

    assert observation.ok is False
    assert observation.error and "tool_error" in observation.error
    assert "非法 URL" in observation.error


def test_unknown_tool_name_raises_before_calling():
    async def run():
        async with make_client() as client:
            await initialize(client)
            with pytest.raises(KeyError):
                await call_tool(
                    client, "delete_database", {}, ["search_news", "browse"]
                )

    asyncio.run(run())
