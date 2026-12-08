"""09 课：MCPToolAdapter——把 tools/list 的结果对齐成 07 的 ActionSpec。

07 的 ActionSpec 有四项：name / description / args / func。
MCP 的 tools/list 也给出四项：name / description / inputSchema /（通过 tools/call 执行）。
适配器做的只是“对齐”，不改语义：

| 07 ActionSpec | MCP tool                   | 适配规则                                   |
| ------------- | -------------------------- | ------------------------------------------ |
| name          | name                       | 加命名空间：`{server}.{tool}`              |
| description   | description                | 原样保留：Server 是能力的权威说明方         |
| args          | inputSchema                | 原样保留：调用前用它做 Host 侧校验          |
| func          | client.call_tool           | 由 bridge 生成：远程调用 → Observation      |

适配结果就是 07 的 ActionSpec，不是另一种 spec：由 sync.register_server 注册进
ActionManager，和本地函数同在一个目录、走同一个调用入口。
额外的来源信息（source / server / read_only）是 ActionSpec 的可选字段。
"""

from __future__ import annotations

from typing import Any, Callable

from src.code.action_manager.manager import ActionSpec

from .bridge import DEFAULT_TIMEOUT_S, make_remote_func, namespaced

NAMESPACE_SEP = "."

TransportHook = Callable[[str, str], None]


def _field(tool: Any, key: str, default: Any = None) -> Any:
    """同时兼容协议对象（mcp.types.Tool）与普通字典（离线 fake）。"""
    if isinstance(tool, dict):
        return tool.get(key, default)
    return getattr(tool, key, default)


def _annotation(annotations: Any, key: str) -> bool | None:
    if annotations is None:
        return None
    if isinstance(annotations, dict):  # 线上 JSON 形态：readOnlyHint / read_only_hint
        return annotations.get(key, annotations.get(_camel(key)))
    # SDK 对象：MCP SDK v2 已把字段改名为 read_only_hint，旧名只留弃用警告
    return getattr(annotations, key, None)


def _camel(key: str) -> str:
    first, *rest = key.split("_")
    return first + "".join(part.title() for part in rest)


class MCPToolAdapter:
    """把一个 Server 的 tools/list 结果适配成 07 的 ActionSpec 列表。

    `client` 只需满足 fastmcp Client 的子集：
    `list_tools()`、`call_tool(name, arguments, raise_on_error=False, timeout=...)`、
    `is_connected()`。离线实验用 fake client 即可，不需要真实 Server。
    """

    def __init__(self, server: str, client: Any, *, timeout: float = DEFAULT_TIMEOUT_S):
        server = (server or "").strip()
        if not server:
            raise ValueError("server 名称不能为空")
        if NAMESPACE_SEP in server:
            raise ValueError(f"server 名称不能包含命名空间分隔符 {NAMESPACE_SEP!r}: {server}")
        self.server = server
        self.client = client
        self.timeout = timeout

    async def load(
        self, *, on_transport_error: TransportHook | None = None
    ) -> list[ActionSpec]:
        """发现：拉取 tools/list 并逐个适配。"""
        return self.adapt_all(
            await self.client.list_tools(), on_transport_error=on_transport_error
        )

    def adapt_all(
        self,
        tools: list[Any],
        *,
        on_transport_error: TransportHook | None = None,
    ) -> list[ActionSpec]:
        specs: list[ActionSpec] = []
        seen: set[str] = set()
        for tool in tools:
            spec = self.adapt(tool, on_transport_error=on_transport_error)
            remote_name = spec.name.removeprefix(f"{self.server}{NAMESPACE_SEP}")
            if remote_name in seen:
                raise ValueError(f"Server {self.server} 重复声明工具: {remote_name}")
            seen.add(remote_name)
            specs.append(spec)
        return specs

    def adapt(
        self, tool: Any, *, on_transport_error: TransportHook | None = None
    ) -> ActionSpec:
        remote_name = str(_field(tool, "name") or "").strip()
        if not remote_name:
            raise ValueError(f"Server {self.server} 声明了无名称的工具")
        schema = _field(tool, "input_schema") or _field(tool, "inputSchema") or {
            "type": "object",
            "properties": {},
        }
        annotations = _field(tool, "annotations")
        # 规范默认值：readOnlyHint=false、destructiveHint=true → 未声明即按写工具对待
        read_only = _annotation(annotations, "read_only_hint")
        return ActionSpec(
            name=namespaced(self.server, remote_name),
            description=str(_field(tool, "description") or "").strip(),
            args_model=None,  # 参数格式用 Server 原样的 inputSchema，不推导 pydantic 模型
            func=make_remote_func(
                self.client,
                self.server,
                remote_name,
                schema,
                timeout=self.timeout,
                on_transport_error=on_transport_error,
            ),
            schema=schema,
            source="mcp",
            server=self.server,
            read_only=bool(read_only),
        )


__all__ = ["NAMESPACE_SEP", "ActionSpec", "MCPToolAdapter", "namespaced"]
