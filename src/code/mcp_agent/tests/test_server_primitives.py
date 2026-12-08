"""三类原语补齐：Resource 与 Prompt 的声明与读取（进程内连接）。"""

from __future__ import annotations

import asyncio

from fastmcp import Client

from src.code.mcp_agent.server import mcp


def test_resource_template_declared_and_readable():
    async def run():
        async with Client(mcp) as client:
            templates = await client.list_resource_templates()
            contents = await client.read_resource("reports://daily/2026-12-08")
            return [t.uri_template for t in templates], contents[0].text

    uri_templates, text = asyncio.run(run())

    assert uri_templates == ["reports://daily/{date}"]
    assert "2026-12-08" in text
    assert "OpenAI" in text  # 日报内容由既有的 _FAKE_NEWS 拼装


def test_prompt_declared_and_renders_user_message():
    async def run():
        async with Client(mcp) as client:
            prompts = await client.list_prompts()
            result = await client.get_prompt("weekly_digest", {"topic": "OpenAI"})
            return [p.name for p in prompts], result.messages[0].role, result.messages[0].content.text

    names, role, text = asyncio.run(run())

    assert names == ["weekly_digest"]
    assert role == "user"
    assert "OpenAI" in text and "周报" in text
