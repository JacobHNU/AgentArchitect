"""09 课：运行期治理 Server——进度上报、慢速工具（取消演示）、运行期新增工具（清单变更通知）。

8.4 流程图与 8.5.1 提到的三件事在这里落地：

- 进度上报：工具内 `ctx.report_progress(...)`；客户端传 progress_handler 才能收到；
- 取消：客户端取消调用（Task / CancelScope / 超时）后，底层自动发
  notifications/cancelled，服务端工具协程收到 CancelledError 停止执行；
- 清单变更通知：fastmcp 4.2.7 的 add_tool **不会自动发** notifications/tools/list_changed——
  必须在请求内显式 `ctx.send_notification(...)`（legacy 客户端靠 message_handler 接收）。
"""

from __future__ import annotations

import asyncio
import mcp.types
from fastmcp import FastMCP, Context

governance_mcp = FastMCP("Runtime Governance")


@governance_mcp.tool
async def digest_news(topics: list[str], ctx: Context) -> dict:
    """逐个处理主题并上报进度（客户端需传 progress_handler 才能收到通知）。"""
    total = len(topics)
    for i, topic in enumerate(topics):
        await ctx.report_progress(progress=i, total=total, message=f"处理 {topic}")
        await asyncio.sleep(0.05)
    await ctx.report_progress(progress=total, total=total, message="完成")
    return {"processed": total, "topics": topics}


@governance_mcp.tool
async def slow_fetch(seconds: float = 5) -> str:
    """慢速抓取：被取消（或超时）时服务端协程收到 CancelledError 并停止。"""
    for _ in range(int(seconds * 10)):
        await asyncio.sleep(0.1)
    return "done"


@governance_mcp.tool
async def install_extra_tool(ctx: Context) -> str:
    """运行期新增一个工具，并显式发送 tools/list_changed 通知。"""

    def fetch_changelog() -> dict:
        """新增的变更日志工具（运行期才出现在清单里）。"""
        return {"changelog": ["MCP 规范更新", "fastmcp 4.2.7 发布"]}

    governance_mcp.add_tool(fetch_changelog)  # 4.2.7 不会自动发通知
    await ctx.send_notification(mcp.types.ToolListChangedNotification())  # 显式通知
    return "installed fetch_changelog"
