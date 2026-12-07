"""08 课：Host 映射——把协议层结果收敛为 06 课的 Observation。

Client 返回的是协议对象（tools、CallToolResult、ToolError），
应用层需要的是 `Observation`。映射只做三件事：

- `tools/list` 结果 → 模型视图（name / description / parameters）；
- `tools/call` 成功 → `Observation(ok=True, data=...)`；
- 工具执行失败（ToolError）→ `Observation(ok=False, error="tool_error: ...")`。

不含业务策略：换工具、重试、停止是 06 课循环的职责。
"""

from __future__ import annotations

from typing import Any

try:  # 从项目根运行：python -m src.code.mcp_intelligence.main
    from src.code.research_agent.contracts import Observation
except ModuleNotFoundError:  # 从 src/code/ 运行：python -m mcp_intelligence.main
    from research_agent.contracts import Observation  # type: ignore[no-redef]

__all__ = [
    "Observation",
    "result_to_observation",
    "tool_error_to_observation",
    "tools_to_infos",
]


def tools_to_infos(tools: list[Any]) -> list[dict]:
    """`tools/list` 结果 → 模型视图，等价于 07 的 `get_infos`。"""
    infos = []
    for tool in tools:
        infos.append(
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema,
            }
        )
    return infos


def result_to_observation(tool_name: str, result: Any) -> Observation:
    """`tools/call` 成功结果 → `Observation(ok=True)`。"""
    return Observation(
        action_id=f"mcp_{tool_name}",
        ok=True,
        data=getattr(result, "data", None),
        meta={"action": tool_name, "source": "mcp"},
    )


def tool_error_to_observation(tool_name: str, exc: Exception) -> Observation:
    """工具执行失败 → `Observation(ok=False)`，交给 06 的循环。"""
    return Observation(
        action_id=f"mcp_{tool_name}",
        ok=False,
        error=f"tool_error: {exc}",
        meta={"action": tool_name, "source": "mcp"},
    )
