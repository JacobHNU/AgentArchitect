"""E9：HTTP（Streamable HTTP）部署 + 鉴权透传——真实子进程 + Bearer 令牌三态。"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import MCPError, ToolError

PROJECT_ROOT = next(
    (p for p in (Path(__file__).parents) if (p / "src" / "code" / "mcp_agent").exists()),
    Path.cwd(),
)
PORT = 8931
BASE = f"http://127.0.0.1:{PORT}"
URL = f"{BASE}/mcp"


@pytest.fixture(scope="module")
def http_url() -> str:
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.code.mcp_agent.http_server", "--port", str(PORT)],
        cwd=str(PROJECT_ROOT),
    )
    deadline = time.time() + 25
    ready = False
    while time.time() < deadline:
        try:
            if httpx.get(f"{BASE}/healthz", timeout=1).status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.3)
    if not ready:
        proc.terminate()
        raise RuntimeError("HTTP Server 未在 25 秒内就绪")
    yield URL
    proc.terminate()
    proc.wait(timeout=10)


def test_healthz_endpoint(http_url):
    response = httpx.get(f"{BASE}/healthz", timeout=5)
    assert response.status_code == 200
    assert response.text == "ok"


def test_ping_over_http(http_url):
    async def run():
        client = Client(http_url, auth="alice-readonly-token", mode="legacy", auto_initialize=False)
        async with client:
            await client.initialize()
            return await client.ping()

    assert asyncio.run(run()) is True  # legacy 会话支持 ping；不抛错即通过


def test_read_scope_allows_search(http_url):
    async def run():
        client = Client(http_url, auth="alice-readonly-token", mode="legacy", auto_initialize=False)
        async with client:
            await client.initialize()
            result = await client.call_tool("search_news", {"query": "openai"})
            return result.data

    data = asyncio.run(run())
    assert data["query"] == "openai"
    assert data["items"]


def test_write_without_write_scope_is_rejected(http_url):
    async def run():
        client = Client(http_url, auth="alice-readonly-token", mode="legacy", auto_initialize=False)
        async with client:
            await client.initialize()
            await client.call_tool("save_report", {"title": "t", "content": "c"})

    with pytest.raises(ToolError) as excinfo:  # Server 侧授权拒绝 → 工具层错误回执
        asyncio.run(run())
    assert "insufficient_scope: technews.write" in str(excinfo.value)


def test_write_with_write_scope_passes_and_audits_caller(http_url):
    async def run():
        client = Client(http_url, auth="bob-readwrite-token", mode="legacy", auto_initialize=False)
        async with client:
            await client.initialize()
            result = await client.call_tool("save_report", {"title": "简报", "content": "GPT-5.2 发布"})
            return result.data

    data = asyncio.run(run())
    assert data["saved"] is True
    assert data["executed_as"] == "bob@company.com"  # 鉴权透传：Server 知道真实调用者


def test_missing_token_is_rejected(http_url):
    async def run():
        client = Client(http_url, mode="legacy", auto_initialize=False)
        async with client:
            await client.initialize()
            await client.list_tools()

    with pytest.raises(MCPError):  # 401：无 Authorization 头
        asyncio.run(run())
