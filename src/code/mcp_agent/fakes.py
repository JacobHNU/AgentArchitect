"""09 课：离线 fake client——E1 / E2 / E3 / E4 不需要真实 Server。

只实现 bridge 与 adapter 依赖的三个方法，形状与 fastmcp Client 的子集一致：

- `list_tools()`：返回工具声明（字典，和协议 JSON 同形）；
- `call_tool(name, arguments, raise_on_error=False, timeout=None)`：返回结果或抛异常；
- `is_connected()`：模拟连接状态。
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import Any

from fastmcp.exceptions import MCPError


def make_result(
    data: dict[str, Any] | None = None,
    *,
    text: str | None = None,
    is_error: bool = False,
) -> SimpleNamespace:
    """形状与 mcp.types.CallToolResult 的子集一致。"""
    if text is None:
        text = str(data)
    return SimpleNamespace(
        is_error=is_error,
        content=[SimpleNamespace(type="text", text=text)],
        structured_content=deepcopy(data),
    )


class FakeClient:
    """可编程的假 Server：`outcomes[name]` 是结果、异常或返回它们的函数。"""

    def __init__(
        self,
        tools: list[dict[str, Any]],
        outcomes: dict[str, Any] | None = None,
        *,
        connected: bool = True,
    ):
        self.tools = deepcopy(tools)
        self.outcomes = dict(outcomes or {})
        self.connected = connected
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[dict[str, Any]]:
        if not self.connected:
            raise RuntimeError("Client is not connected.")
        return deepcopy(self.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        raise_on_error: bool = True,
        timeout: float | None = None,
    ) -> SimpleNamespace:
        if not self.connected:
            raise RuntimeError("Client is not connected.")
        if name not in {tool["name"] for tool in self.tools}:
            raise MCPError(-32602, "Invalid request parameters")
        arguments = arguments or {}
        self.calls.append((name, deepcopy(arguments)))
        outcome = self.outcomes.get(name, make_result({"echo": arguments}))
        if callable(outcome) and not isinstance(outcome, type):
            outcome = outcome(arguments)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def is_connected(self) -> bool:
        return self.connected


def sample_tools(server: str = "alpha") -> list[dict[str, Any]]:
    """一组形状真实的工具声明：读、读、写。"""
    return [
        {
            "name": "search",
            "description": f"{server}：搜索新闻",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "days": {"type": "integer", "default": 7}},
                "required": ["query"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "browse",
            "description": f"{server}：读取网页正文",
            "inputSchema": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "save",
            "description": f"{server}：保存文档（写操作）",
            "inputSchema": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
            },
        },
    ]
