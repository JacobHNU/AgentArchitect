"""工具分发：白名单、参数校验、超时、异常转 observation。

`validate` 与 `execute` 分开，便于 E2 在 TriggerFlow 中显式发
`action_validated` 事件：先判断命令是否合法，再决定是否真的执行工具。
"""

from __future__ import annotations

import asyncio

from pydantic import ValidationError

from .contracts import ActionCall, Observation
from .tools import Tool, ToolRegistry


class Dispatcher:
    def __init__(self, registry: ToolRegistry, allowed: set[str] | None = None):
        self.registry = registry
        self.allowed = allowed

    def validate(self, call: ActionCall) -> Observation | None:
        """只做执行前检查；返回 None 表示可以执行。

        检查项：工具存在、白名单、参数 schema。
        不检查业务成功与否，也不捕获工具运行时异常。
        """
        tool = self.registry.get(call.name)
        if tool is None:
            return Observation(
                action_id=call.action_id,
                ok=False,
                error=f"unknown_tool: {call.name}",
                meta={"allowed": sorted(self.allowed) if self.allowed else None},
            )
        if self.allowed is not None and call.name not in self.allowed:
            return Observation(
                action_id=call.action_id,
                ok=False,
                error=f"tool_not_allowed: {call.name}",
                meta={},
            )
        try:
            tool.spec.args_model.model_validate(call.arguments)
        except ValidationError as exc:
            first = exc.errors()[0]
            return Observation(
                action_id=call.action_id,
                ok=False,
                error=f"invalid_arguments: {first.get('loc')} {first.get('msg')}",
                meta={"tool": call.name},
            )
        return None

    async def execute(self, call: ActionCall) -> Observation:
        invalid = self.validate(call)
        if invalid is not None:
            return invalid

        tool: Tool | None = self.registry.get(call.name)
        if tool is None:  # validate 已经排除，这里只做类型收窄
            return Observation(action_id=call.action_id, ok=False, error=f"unknown_tool: {call.name}")
        args = tool.spec.args_model.model_validate(call.arguments)

        try:
            result = await asyncio.wait_for(
                tool.run(**args.model_dump()),
                timeout=tool.spec.timeout_s,
            )
        except asyncio.TimeoutError:
            return Observation(
                action_id=call.action_id,
                ok=False,
                error=f"timeout after {tool.spec.timeout_s}s",
                meta={"tool": call.name, "retryable": True},
            )
        except Exception as exc:  # 工具异常不抛给循环
            return Observation(
                action_id=call.action_id,
                ok=False,
                error=f"tool_error: {type(exc).__name__}: {exc}",
                meta={"tool": call.name, "retryable": False},
            )

        return Observation(
            action_id=call.action_id,
            ok=result.ok,
            data=result.data,
            error=result.error,
            meta=result.meta,
        )

    async def execute_many(
        self,
        calls: list[ActionCall],
        concurrency: int = 4,
    ) -> list[Observation]:
        """E8：并发执行一批命令，observation 顺序与输入一致。

        v1 循环默认仍是单动作；需要并行时再显式调用这里。
        """
        if concurrency < 1:
            raise ValueError("concurrency 必须 >= 1")
        semaphore = asyncio.Semaphore(concurrency)

        async def run(call: ActionCall) -> Observation:
            async with semaphore:
                return await self.execute(call)

        return list(await asyncio.gather(*(run(call) for call in calls)))
