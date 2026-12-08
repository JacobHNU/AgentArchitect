"""E10：运行期治理——进度上报、请求取消/超时、清单变更通知（进程内连接）。"""

from __future__ import annotations

import asyncio

import anyio
import mcp.types
import pytest
from fastmcp import Client
from fastmcp.client.messages import MessageHandler
from fastmcp.exceptions import MCPError
from mcp.shared.exceptions import MCPError as SdkMCPError

from src.code.mcp_agent.runtime_governance import governance_mcp


def test_progress_events_reach_client_handler():
    events: list[tuple[float, float | None, str | None]] = []

    async def handler(progress: float, total: float | None, message: str | None) -> None:
        events.append((progress, total, message))

    async def run():
        client = Client(governance_mcp, progress_handler=handler)
        async with client:
            result = await client.call_tool(
                "digest_news", {"topics": ["a", "b", "c"]}, progress_handler=handler
            )
            return result.data

    data = asyncio.run(run())
    assert data["processed"] == 3
    assert [round(p) for p, _, _ in events] == [0, 1, 2, 3]
    assert events[-1] == (3.0, 3.0, "完成")


def test_timeout_sends_cancelled_and_raises_then_session_survives():
    async def run():
        async with Client(governance_mcp, mode="legacy", auto_initialize=False) as client:
            await client.initialize()
            with pytest.raises(MCPError) as excinfo:
                await client.call_tool("slow_fetch", {"seconds": 5}, timeout=0.3)
            # 会话没有被超时破坏：换一个快调用仍然正常
            result = await client.call_tool("slow_fetch", {"seconds": 0.05})
            return str(excinfo.value), result.data

    message, data = asyncio.run(run())
    assert "timed out" in message
    assert data == "done"


def test_task_cancellation_interrupts_server_tool_and_session_survives():
    async def run():
        async with Client(governance_mcp, mode="legacy", auto_initialize=False) as client:
            await client.initialize()
            with anyio.move_on_after(0.2) as scope:  # 客户端取消在途调用
                await client.call_tool("slow_fetch", {"seconds": 5})
            assert scope.cancelled_caught is True
            result = await client.call_tool("slow_fetch", {"seconds": 0.05})
            return result.data

    assert asyncio.run(run()) == "done"


def test_list_changed_notification_reaches_message_handler():
    received: list[str] = []

    class Handler(MessageHandler):
        async def on_tool_list_changed(self, notification: mcp.types.ToolListChangedNotification) -> None:
            received.append(notification.method)

    async def run():
        client = Client(governance_mcp, mode="legacy", auto_initialize=False, message_handler=Handler())
        async with client:
            await client.initialize()
            names_before = {t.name for t in await client.list_tools()}
            await client.call_tool("install_extra_tool", {})
            await asyncio.sleep(0.3)  # 留出通知送达时间
            names_after = {t.name for t in await client.list_tools()}
            return names_before, names_after

    before, after = asyncio.run(run())
    assert "fetch_changelog" not in before
    assert "fetch_changelog" in after          # 运行期新增的工具出现在清单里
    assert received == ["notifications/tools/list_changed"]
