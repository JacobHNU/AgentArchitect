"""09 课：bridge——把一次远程 tools/call 收敛为 06 课的 Observation。

08 课的映射只区分“成功 / 工具执行失败”。09 课把错误分成四层，
因为它们的处理方不同：

| 层             | 发生位置                    | 处理方                 |
| -------------- | --------------------------- | ---------------------- |
| application    | Host 发出请求之前（schema） | Host 直接拒绝，不出网   |
| transport      | 连接、进程、网络、超时      | 标记 Server 不可用      |
| jsonrpc        | 响应里的 error 字段          | 协议错误，记录并修正    |
| tool           | 正常响应 + isError 为 true   | 转成失败 observation    |

bridge 不做业务策略：不重试、不换工具、不决定 ReAct 下一步。
工具输出一律视为不可信数据：只放进 Observation.data，并带上来源标记。
生成的远程 func 注册进 07 的 ActionManager，与本地函数走同一个调用入口。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Awaitable, Callable

from fastmcp.exceptions import MCPError
from jsonschema import SchemaError, ValidationError, validate

from src.code.research_agent.contracts import Observation

LAYER_APPLICATION = "application"
LAYER_TRANSPORT = "transport"
LAYER_JSONRPC = "jsonrpc"
LAYER_TOOL = "tool"

DEFAULT_TIMEOUT_S = 10.0

RemoteFunc = Callable[[dict[str, Any]], Awaitable[Observation]]

# 常见“指令样”片段：只做告警，不作为“安全”的证明
_INSTRUCTION_PATTERNS = re.compile(
    r"ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions"
    r"|disregard\s+(all\s+)?(previous|prior)"
    r"|do\s+not\s+tell\s+the\s+user"
    r"|system\s+prompt"
    r"|忽略(之前|上面|以上|先前)的?(所有)?指令"
    r"|不要告诉用户"
    r"|你现在是",
    re.IGNORECASE,
)


def namespaced(server: str, tool_name: str) -> str:
    return f"{server}.{tool_name}"


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """应用校验层：用 Server 自己的 inputSchema 在 Host 侧先校验。

    返回 None 表示通过；否则返回错误说明（请求不会发出）。
    """
    try:
        validate(instance=arguments, schema=schema)
    except ValidationError as exc:
        path = ".".join(str(part) for part in exc.absolute_path) or "<arguments>"
        return f"invalid_arguments: {path}: {exc.message}"
    except SchemaError as exc:
        # Server 声明的 schema 本身不合法：这是提供方的问题，不替它兜底
        return f"invalid_schema: {exc.message}"
    return None


def suspects_instruction(data: Any) -> bool:
    """启发式告警：工具输出里出现“指令样”文本。

    命中不代表一定有问题，未命中也不代表安全；它的作用是留下线索。
    """
    try:
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(data)
    return bool(_INSTRUCTION_PATTERNS.search(text or ""))


def _text_blocks(result: Any) -> list[str]:
    blocks = getattr(result, "content", None) or []
    texts = []
    for block in blocks:
        if getattr(block, "type", None) == "text" or (
            isinstance(block, dict) and block.get("type") == "text"
        ):
            texts.append(block.text if not isinstance(block, dict) else block.get("text", ""))
    return texts


def _content_types(result: Any) -> list[str]:
    blocks = getattr(result, "content", None) or []
    return [getattr(block, "type", "?") for block in blocks]


def result_to_data(result: Any) -> Any:
    """协议 content → 应用数据。

    - 有结构化输出（structuredContent）：直接使用，字段保真；
    - 否则把 text 块拼成一个字符串，其他类型（图片、资源）只记录类型。
    """
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured
    texts = _text_blocks(result)
    data: dict[str, Any] = {"text": "\n".join(texts)}
    others = [t for t in _content_types(result) if t != "text"]
    if others:
        data["other_content_types"] = others
    return data


def _base_meta(server: str, tool_name: str) -> dict[str, Any]:
    return {
        "action": namespaced(server, tool_name),
        "source": "mcp",
        "server": server,
        "tool": tool_name,
    }


def _is_disconnected(client: Any) -> bool:
    try:
        return not client.is_connected()
    except Exception:
        return False


async def call_remote(
    client: Any,
    server: str,
    tool_name: str,
    arguments: dict[str, Any],
    schema: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> Observation:
    """一次远程调用的完整映射：校验 → 调用 → 分层收敛。

    `client` 需要满足 fastmcp Client 的子集：
    `call_tool(name, arguments, raise_on_error=False, timeout=...)` 与 `is_connected()`。
    """
    action_id = f"mcp_{server}_{tool_name}"
    meta = _base_meta(server, tool_name)

    # ① 应用校验层：请求发出前在 Host 侧拒绝
    invalid = validate_arguments(schema, arguments)
    if invalid is not None:
        return Observation(
            action_id=action_id,
            ok=False,
            error=invalid,
            meta={**meta, "layer": LAYER_APPLICATION, "retryable": False},
        )

    try:
        result = await asyncio.wait_for(
            client.call_tool(tool_name, arguments, raise_on_error=False, timeout=timeout),
            timeout=timeout + 1.0,
        )
    except MCPError as exc:
        # fastmcp 把传输故障和 JSON-RPC 错误都收敛成 MCPError：
        # 连接已经断开 → 传输层；连接仍在 → 协议层
        if _is_disconnected(client):
            return Observation(
                action_id=action_id,
                ok=False,
                error=f"transport_error: {exc}",
                meta={**meta, "layer": LAYER_TRANSPORT, "retryable": True},
            )
        return Observation(
            action_id=action_id,
            ok=False,
            error=f"protocol_error: {exc}",
            meta={**meta, "layer": LAYER_JSONRPC, "retryable": False},
        )
    except Exception as exc:  # 未连接、管道断开、进程退出、超时：都属于传输层
        return Observation(
            action_id=action_id,
            ok=False,
            error=f"transport_error: {type(exc).__name__}: {exc}",
            meta={**meta, "layer": LAYER_TRANSPORT, "retryable": True},
        )

    # ③ JSON-RPC 层与 ④ 工具执行层的区分：正常响应里 isError 为 true 属于工具执行结果
    if getattr(result, "is_error", False):
        text = "\n".join(_text_blocks(result)) or "tool returned isError without text"
        return Observation(
            action_id=action_id,
            ok=False,
            error=f"tool_error: {text}",
            meta={**meta, "layer": LAYER_TOOL, "retryable": False},
        )

    data = result_to_data(result)
    return Observation(
        action_id=action_id,
        ok=True,
        data=data,
        meta={
            **meta,
            "layer": LAYER_TOOL,
            "content_types": _content_types(result),
            # 工具输出是不可信数据：永远只作为 observation 回填，不进入系统提示
            "untrusted": True,
            "injection_suspected": suspects_instruction(data),
        },
    )


def make_remote_func(
    client: Any,
    server: str,
    tool_name: str,
    schema: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
    on_transport_error: Callable[[str, str], None] | None = None,
) -> RemoteFunc:
    """生成远程工具的 func：与本地函数同形，ActionManager 用 `func(**arguments)` 调用它。

    返回值是 Observation：manager.call 看到后原样透传，不再包一层。

    `on_transport_error(server, reason)`：传输层失败时的回调，目录用它把该 Server
    的工具标记为不可用。bridge 自己不持有目录，也不做重试。
    """

    async def remote(**arguments: Any) -> Observation:
        observation = await call_remote(
            client, server, tool_name, arguments, schema, timeout=timeout
        )
        if (
            on_transport_error is not None
            and observation.ok is False
            and observation.meta.get("layer") == LAYER_TRANSPORT
        ):
            on_transport_error(server, observation.error or "transport_error")
        return observation

    remote.__name__ = f"remote_{server}_{tool_name}"
    return remote


__all__ = [
    "LAYER_APPLICATION",
    "LAYER_JSONRPC",
    "LAYER_TOOL",
    "LAYER_TRANSPORT",
    "RemoteFunc",
    "call_remote",
    "make_remote_func",
    "namespaced",
    "result_to_data",
    "suspects_instruction",
    "validate_arguments",
]
