"""E2：用 TriggerFlow 重写 ReAct 回路。

事件与回边：

    START
      └─ start ──────────────► model_requested
                                  │
                                  ▼
                               propose ──final──► final_ready
                                  │
                             action_proposed
                                  │
                                  ▼
                           execute_action
                                  │
                          action_validated
                                  │
                            tool_executed
                                  │
                          observation_added ──► model_requested（回边）

与 `loop.run_loop` 的显式 while 版本相比，状态、事件、回边和停止条件
都由 TriggerFlow 的运行器保存；业务契约仍然是 ActionProposal /
ActionCall / Observation / LoopState。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agently.core.orchestration.TriggerFlow.TriggerFlow import TriggerFlow

from .contracts import ActionCall, ActionProposal, LoopState
from .dispatcher import Dispatcher
from .loop import proposal_signature, validate_final
from .model import ModelAdapter


@dataclass
class FlowEvent:
    """一次回路事件，用于和 E1 做行为对比与排障。"""

    name: str
    step: int
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "step": self.step, "detail": self.detail}


def build_react_flow(
    model: ModelAdapter,
    dispatcher: Dispatcher,
    max_steps: int = 6,
    require_citations: bool = True,
    events: list[FlowEvent] | None = None,
) -> TriggerFlow:
    """构建 ReAct TriggerFlow。返回值为流程定义，可重复 start。"""
    flow = TriggerFlow(name="react-flow")
    events = events if events is not None else []

    def record(name: str, state: LoopState, **detail: Any) -> None:
        events.append(FlowEvent(name=name, step=state.step, detail=detail))

    def fail(data: Any, state: LoopState, error: str, reason: str) -> dict[str, Any]:
        state.status = "failed"
        state.error = error
        record("stopped", state, reason=reason, error=error)
        data.state.set("final_state", state.model_dump())
        return state.model_dump()

    @flow.chunk("start")
    async def start(data):
        state = LoopState.model_validate(data.value)
        return state.model_dump()

    @flow.chunk("propose")
    async def propose(data):
        state = LoopState.model_validate(data.value)
        record("model_requested", state)

        if state.step >= state.max_steps:
            return fail(data, state, "max_steps", "max_steps")

        try:
            proposal = await model.propose(state)
        except Exception as exc:
            return fail(
                data,
                state,
                f"model_error: {type(exc).__name__}: {exc}",
                "model_error",
            )

        if proposal.kind == "final":
            errors = validate_final(
                proposal.answer, state.observations, require_citations
            )
            if errors:
                return fail(data, state, "; ".join(errors), "invalid_final")
            state.status = "final"
            state.final_answer = proposal.answer
            record("final_ready", state)
            data.state.set("final_state", state.model_dump())
            return state.model_dump()

        signature = proposal_signature(proposal)
        if signature == data.state.get("last_signature"):
            return fail(data, state, "repeated_action", "repeated_action")
        data.state.set("last_signature", signature)

        record(
            "action_proposed",
            state,
            action=proposal.action,
            arguments=proposal.arguments,
            thought=proposal.thought,
        )
        await data.async_emit(
            "action_proposed",
            {"state": state.model_dump(), "proposal": proposal.model_dump()},
        )
        return state.model_dump()

    @flow.chunk("execute_action")
    async def execute_action(data):
        state = LoopState.model_validate(data.value["state"])
        proposal = ActionProposal.model_validate(data.value["proposal"])

        call = ActionCall(
            action_id=f"act_{state.step + 1}",
            name=proposal.action or "",
            arguments=proposal.arguments or {},
            step=state.step + 1,
        )

        invalid = dispatcher.validate(call)
        if invalid is not None:
            # 模型输出“合法 JSON 但命令不合法”：直接转 observation
            record(
                "action_validated",
                state,
                action_id=call.action_id,
                ok=False,
                error=invalid.error,
            )
            observation = invalid
        else:
            record("action_validated", state, action_id=call.action_id, ok=True)
            observation = await dispatcher.execute(call)
            record(
                "tool_executed",
                state,
                action_id=call.action_id,
                ok=observation.ok,
                error=observation.error,
            )

        state.actions.append(call)
        state.observations.append(observation)
        state.step += 1

        record(
            "observation_added",
            state,
            action_id=call.action_id,
            ok=observation.ok,
            error=observation.error,
        )
        # 回边：带着新 observation 回到下一次 model_requested
        await data.async_emit("observation_added", state.model_dump())
        return state.model_dump()

    flow.when("START").to(start)
    flow.when(start).to(propose)
    flow.when("action_proposed").to(execute_action)
    flow.when("observation_added").to(propose)
    return flow


async def run_flow(
    goal: str,
    model: ModelAdapter,
    dispatcher: Dispatcher,
    max_steps: int = 6,
    require_citations: bool = True,
) -> tuple[LoopState, list[FlowEvent]]:
    """运行 TriggerFlow 版本，返回最终状态与事件序列。"""
    events: list[FlowEvent] = []
    flow = build_react_flow(
        model,
        dispatcher,
        max_steps=max_steps,
        require_citations=require_citations,
        events=events,
    )
    initial = LoopState(goal=goal, max_steps=max_steps)
    result = await flow.async_start(initial.model_dump())

    payload = result.get("final_state") if isinstance(result, dict) else None
    if not isinstance(payload, dict):
        raise RuntimeError(f"TriggerFlow 未产生 final_state: {result!r}")
    return LoopState.model_validate(payload), events
