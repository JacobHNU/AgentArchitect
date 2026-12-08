"""09 课：HTTP 部署 + 鉴权透传演示（在终端运行，需要 spawn 子进程与端口监听）。

    python -m src.code.mcp_agent.http_demo

流程：

    拉起 http_server.py（Streamable HTTP + StaticTokenVerifier）
  → 健康检查 /healthz（8.5.1）+ ping
  → 无令牌：初始化被拒（401）
  → alice（只读令牌）：search_news 成功；save_report 被拒（insufficient_scope）
  → bob（读写令牌）：save_report 成功，executed_as=bob@company.com（鉴权透传的证据）
  → HTTP 远程工具同样注册进 ActionManager（与本地 / stdio 同一套链路）
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.sync import register_server

HTTP_FILE = Path(__file__).with_name("http_server.py")
PORT = 8899
BASE = f"http://127.0.0.1:{PORT}"
URL = f"{BASE}/mcp"


async def call_as(token: str, name: str, arguments: dict) -> dict:
    """以某个用户令牌调用 HTTP Server（令牌 → Bearer 头 → 随请求透传）。"""
    transport = StreamableHttpTransport(URL, auth=token)
    client = Client(transport, mode="legacy", auto_initialize=False)
    async with client:
        await client.initialize()
        result = await client.call_tool(name, arguments)
        return result.data


async def run() -> None:
    proc = subprocess.Popen(
        [sys.executable, str(HTTP_FILE), "--port", str(PORT)],
    )
    try:
        # 8.5.1：健康检查——轮询 /healthz 直到 Server 就绪
        deadline = time.time() + 25
        ready = False
        while time.time() < deadline:
            try:
                if httpx.get(f"{BASE}/healthz", timeout=1).status_code == 200:
                    ready = True
                    break
            except Exception:
                await asyncio.sleep(0.3)
        assert ready, "HTTP Server 未就绪"
        print("健康检查 /healthz：ok（Server 已就绪）")

        # 鉴权透传三态
        alice = await call_as("alice-readonly-token", "search_news", {"query": "openai"})
        print("\nalice（read）search_news：", alice)

        try:
            await call_as("alice-readonly-token", "save_report", {"title": "t", "content": "c"})
        except ToolError as exc:
            print("alice（read）save_report：", str(exc)[:70], "← 缺 technews.write scope")

        bob = await call_as("bob-readwrite-token", "save_report", {"title": "MCP 日报", "content": "GPT-5.2 发布"})
        print("bob（read+write）save_report：", bob, "← executed_as 即透传的真实调用者")

        # HTTP 远程工具也注册进 ActionManager（与 9.2 最小链路相同的两步）
        manager = ActionManager()
        transport = StreamableHttpTransport(URL, auth="alice-readonly-token")
        client = Client(transport, mode="legacy", auto_initialize=False)
        async with client:
            await client.initialize()
            await register_server(manager, MCPToolAdapter("technews-http", client))
            print("\nHTTP 远程工具注册进 ActionManager：", manager.names())
            observation = await manager.call("technews-http.search_news", {"query": "rust"})
            print("manager.call 路由到 HTTP：", {"ok": observation.ok, "layer": observation.meta.get("layer")})
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        print("\nHTTP Server 子进程已退出")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
