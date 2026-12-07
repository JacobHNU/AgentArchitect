"""E6：应用契约与原生 function calling 协议对照。

这里不调用真实模型，只做两件可验证的事：

1. 把 `ToolSpec` 适配成 OpenAI `tools` 结构；
2. 把原生 `tool_call` 还原成应用级 `ActionCall`；
3. 审计哪些字段是原生协议表达不了的，必须留在应用层。

结论：原生协议能表达 name / description / parameters，但表达不了
`side_effect`、`timeout_s`、`tags`、`allowed` 这类运行时与权限信息。
"""

from __future__ import annotations

import json
from typing import Any

from .contracts import ActionCall, Observation
from .tools import ToolSpec

NATIVE_FIELDS = ("name", "description", "parameters")
APP_ONLY_FIELDS = ("side_effect", "timeout_s", "tags", "allowed")


def to_openai_tool(spec: ToolSpec) -> dict[str, Any]:
    """把应用工具声明适配成 OpenAI function calling 的 tools 项。"""
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
            "strict": True,
        },
    }


def to_openai_tools(specs: list[ToolSpec]) -> list[dict[str, Any]]:
    return [to_openai_tool(spec) for spec in specs]


def parse_openai_tool_call(raw: dict[str, Any], step: int = 1) -> ActionCall:
    """把原生 tool_call 还原成应用级命令。

    `provider_call_id` 只用于审计，业务层仍使用自己的 `action_id`。
    """
    function = raw.get("function")
    if not isinstance(function, dict):
        raise ValueError("tool_call 缺少 function")

    name = function.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("tool_call 缺少 function.name")

    raw_arguments = function.get("arguments", "{}")
    if isinstance(raw_arguments, str):
        try:
            arguments = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"function.arguments 不是合法 JSON: {exc}") from exc
    elif isinstance(raw_arguments, dict):
        arguments = raw_arguments
    else:
        raise ValueError("function.arguments 必须是 JSON 字符串或对象")

    if not isinstance(arguments, dict):
        raise ValueError("function.arguments 必须是对象")

    call_id = raw.get("id")
    return ActionCall(
        action_id=f"act_{step}",
        name=name,
        arguments=arguments,
        step=step,
        provider_call_id=call_id if isinstance(call_id, str) else None,
    )


def to_openai_tool_message(observation: Observation, provider_call_id: str | None = None) -> dict:
    """把 observation 适配成原生 `role="tool"` 消息，便于对照。"""
    return {
        "role": "tool",
        "tool_call_id": provider_call_id or observation.action_id,
        "content": json.dumps(
            {
                "ok": observation.ok,
                "data": observation.data,
                "error": observation.error,
            },
            ensure_ascii=False,
            default=str,
        ),
    }


def contract_coverage(specs: list[ToolSpec]) -> dict[str, Any]:
    """统计原生 schema 能覆盖哪些应用字段，哪些会丢失。"""
    roundtrip_ok = []
    for spec in specs:
        raw = {
            "id": "call_probe",
            "type": "function",
            "function": {"name": spec.name, "arguments": "{}"},
        }
        roundtrip_ok.append(parse_openai_tool_call(raw).name == spec.name)
    return {
        "specs": len(specs),
        "native_fields": list(NATIVE_FIELDS),
        "app_only_fields": list(APP_ONLY_FIELDS),
        "lossy_fields": ["side_effect", "timeout_s", "tags"],
        "name_roundtrip": all(roundtrip_ok),
    }
