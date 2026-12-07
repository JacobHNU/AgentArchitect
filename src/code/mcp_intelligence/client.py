"""08 课：基础 MCP Client——先发现，再调用。

对应 8.4 的最小流程，三步各自显式：

    initialize → tools/list → tools/call

- Client 只负责协议搬运：拉起子进程、握手、发请求；
- 结果到应用层的映射在 mapping.py（Host 视角）；
- 名称未知直接 KeyError：发现和调用是两步，不假设 Server 一定提供某工具。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError

from .mapping import (
    Observation,
    result_to_observation,
    tool_error_to_observation,
    tools_to_infos,
)

SERVER_FILE = Path(__file__).with_name("server.py")


def make_client(server_file: Path | None = None) -> Client:
    """用当前解释器把 server.py 拉成 stdio 子进程。

    - `keep_alive=False`：连接关闭即结束子进程，不留后台进程；
    - `mode="legacy"`：课程演示 initialize 握手。
      fastmcp 4.x 默认 `mode="auto"`，会优先探测新协议并跳过 initialize。
    """
    path = Path(server_file) if server_file is not None else SERVER_FILE
    transport = StdioTransport(
        command=sys.executable, args=[str(path)], keep_alive=False
    )
    return Client(transport, mode="legacy", auto_initialize=False)


async def initialize(client: Client) -> dict:
    """第 1 步：协议握手，拿到协议版本和 Server 身份。"""
    result = await client.initialize()
    return {
        "protocol_version": result.protocol_version,
        "server_name": result.server_info.name if result.server_info else None,
    }


async def list_tool_infos(client: Client) -> list[dict]:
    """第 2 步：发现。`tools/list` 结果投影成模型视图。"""
    tools = await client.list_tools()
    return tools_to_infos(tools)


async def call_tool(
    client: Client,
    name: str,
    arguments: dict[str, Any],
    known_tools: list[str],
) -> Observation:
    """第 3 步：调用。名称必须来自上一步的发现结果。

    - 名称不在 `known_tools`：立即 `KeyError`（配置错误，尽早暴露）；
    - 工具执行失败：`ToolError` 收敛为 `Observation(ok=False)`；
    - 其余异常原样抛出：传输层 / 协议层错误不属于工具执行结果。
    """
    if name not in known_tools:
        raise KeyError(f"Server 未提供该工具: {name}")
    try:
        result = await client.call_tool(name, arguments)
    except ToolError as exc:
        return tool_error_to_observation(name, exc)
    return result_to_observation(name, result)
