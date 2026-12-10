"""11 课：带收敛约束的 ReAct 循环——在 06 课循环之上加"产品化的停止条件"。

06 的循环只有两个出口：模型说 final、步数用完。产品里不够用，
本模块补齐 notebook 6.2 的收敛机制：

| 机制 | 实现 | 表现 |
| --- | --- | --- |
| 步数上限 | `max_steps`（默认 8） | 超过后 failed/max_steps，上层生成部分方案 |
| 重复调用 | `hash(action, arguments)` 全程记录 | 重复提案不执行，注入拒绝 observation 让模型换策略 |
| 工具重试上限 | 同一外部工具最多执行 `max_tool_attempts` 次 | 第 3 次提案同一工具直接注入拒绝 |
| 工具连续失败 | 连续失败达 `max_consecutive_failures` 次 | 后续 action 提案被注入"请总结或澄清"，不再执行 |
| 预算 | 墙钟 `budget_s` | 超时 failed/budget_exceeded |
| 用户澄清 | `kind="clarify"` 提案 | paused + 问题文本，不猜、不编造 |
| 澄清上限 | 会话已追问 `clarifications_used` ≥ `max_clarifications`（验收标准：最多追问 2 轮） | 再提 clarify 注入"给部分方案"，不再暂停 |

每个阶段发步骤事件（model_requested / action_proposed / action_validated /
tool_started / tool_finished / observation_added / plan_updated / final_ready /
error / need_clarification），卡片更新由 events.ProgressReporter 处理，本模块只管发。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from src.code.research_agent.contracts import ActionCall, ActionProposal, LoopState, Observation
from src.code.research_agent.model import ModelAdapter

from .events import EventStream


@dataclass
class ConvergenceConfig:
    max_steps: int = 8
    max_tool_attempts: int = 2          # 同一外部工具最多执行次数（无论成败）
    max_consecutive_failures: int = 3   # 连续失败达此数后，注入"总结或澄清"拒绝
    max_clarifications: int = 2         # 每会话最多向用户追问的轮数（验收标准 2）
    budget_s: float = 300.0             # 墙钟预算（真实 LLM 每轮决策 20~40s，多步 turn 需要余量）
    max_repeats_per_signature: int = 1  # 同一 (action, arguments) 最多执行次数
    # 本地工作区工具豁免次数上限：它们是持久化通道，一轮内合法地多次调用
    # （每查到一个证据就 write 一次）；重复 (action, arguments) 仍会被签名拒绝兜住
    local_tools: tuple[str, ...] = ("workspace.read", "workspace.write")


@dataclass
class TurnLoopResult:
    state: LoopState
    clarify_question: str | None = None
    events: list[str] = field(default_factory=list)


def _signature(proposal: ActionProposal) -> str:
    import json

    return json.dumps(
        {"name": proposal.action, "arguments": proposal.arguments},
        ensure_ascii=False,
        sort_keys=True,
    )


def _rejection(call_name: str, reason: str) -> Observation:
    return Observation(
        action_id="convergence",
        ok=False,
        error=reason,
        meta={"layer": "convergence", "tool": call_name},
    )


class ConvergenceLoop:
    """用法与 06 的 run_loop 一致：run(goal, model, dispatcher) -> TurnLoopResult。"""

    def __init__(
        self,
        dispatcher: Any,
        config: ConvergenceConfig | None = None,
        *,
        events: EventStream | None = None,
        clock: Any = None,
    ):
        self._dispatcher = dispatcher
        self.config = config or ConvergenceConfig()
        self.events = events or EventStream()
        self._clock = clock or time.monotonic

    async def run(
        self,
        goal: str,
        model: ModelAdapter,
        state: LoopState | None = None,
        *,
        clarifications_used: int = 0,
    ) -> TurnLoopResult:
        """`clarifications_used`：本会话此前已向用户追问的轮数（来自 data.asked_questions）。"""
        cfg = self.config
        state = state or LoopState(goal=goal, max_steps=cfg.max_steps)
        state.max_steps = cfg.max_steps
        deadline = self._clock() + cfg.budget_s

        seen_signatures: dict[str, int] = {}
        tool_attempts: dict[str, int] = {}
        consecutive_rejections = 0
        consecutive_failures = 0

        while state.step < state.max_steps:
            if self._clock() >= deadline:
                state.status = "failed"
                state.error = "budget_exceeded"
                self.events.emit("error", step=state.step, text="预算耗尽")
                return TurnLoopResult(state=state)

            self.events.emit("model_requested", step=state.step)
            try:
                proposal = await model.propose(state)
            except Exception as exc:
                state.status = "failed"
                state.error = f"model_error: {type(exc).__name__}: {str(exc)[:120]}"
                self.events.emit("error", step=state.step, text=state.error)
                return TurnLoopResult(state=state)

            # ---- 澄清：不猜、不编造；超过会话追问上限则注入拒绝，逼部分方案 ----
            if proposal.kind == "clarify":
                question = (proposal.answer or "").strip()
                if clarifications_used >= cfg.max_clarifications:
                    observation = _rejection(
                        "",
                        f"clarify_limit: 已向用户追问 {clarifications_used} 次"
                        f"（上限 {cfg.max_clarifications}），不能再问；"
                        "请基于已有证据给出部分方案（final），并明确标注未完成项",
                    )
                    state.observations.append(observation)
                    self.events.emit(
                        "observation_added",
                        step=state.step,
                        text="追问已达上限",
                        payload={"summary": "追问达上限，请基于已有证据给部分方案"},
                    )
                    consecutive_rejections += 1
                    if consecutive_rejections >= 4:
                        state.status = "failed"
                        state.error = "convergence_stuck: 模型连续提出被拒绝的提案"
                        self.events.emit("error", step=state.step, text=state.error)
                        return TurnLoopResult(state=state)
                    continue
                state.status = "paused"
                state.final_answer = None
                self.events.emit("need_clarification", step=state.step, text=question)
                return TurnLoopResult(state=state, clarify_question=question)

            # ---- 最终答案 ----
            if proposal.kind == "final":
                state.status = "final"
                state.final_answer = proposal.answer
                self.events.emit("final_ready", step=state.step, text="方案已生成")
                return TurnLoopResult(state=state)

            # ---- 重复调用：拒绝执行，注入换策略提示（带证据状态） ----
            signature = _signature(proposal)
            rejected = False
            if seen_signatures.get(signature, 0) >= cfg.max_repeats_per_signature:
                observation = _rejection(
                    proposal.action or "",
                    f"repeated_action: 相同的 (action, arguments) 已经执行过，结果已在历史 observation 里。"
                    f"不要再原样重试；如需新信息请换工具或换参数，否则请立即 kind=final "
                    f"基于已有证据给出方案（标注未完成项）或 kind=clarify 向用户提问",
                )
                state.observations.append(observation)
                self.events.emit(
                    "observation_added",
                    step=state.step,
                    text="重复调用被拒绝",
                    payload={"summary": "重复调用被拒绝，请换策略或立即总结"},
                )
                rejected = True
            else:
                seen_signatures[signature] = seen_signatures.get(signature, 0) + 1

            # ---- 工具次数上限：同一外部工具最多执行 max_tool_attempts 次 ----
            tool_name = proposal.action or ""
            if (
                not rejected
                and tool_name not in cfg.local_tools
                and tool_attempts.get(tool_name, 0) >= cfg.max_tool_attempts
            ):
                observation = _rejection(
                    tool_name,
                    f"tool_attempt_limit: {tool_name} 已执行 {cfg.max_tool_attempts} 次，请换工具或改参数",
                )
                state.observations.append(observation)
                self.events.emit(
                    "observation_added",
                    step=state.step,
                    text="工具次数超限",
                    payload={"summary": f"{tool_name} 次数超限，请换策略"},
                )
                rejected = True

            # ---- 工具连续失败：达到阈值后不再执行 action，注入"总结或澄清" ----
            if (
                not rejected
                and consecutive_failures >= cfg.max_consecutive_failures
            ):
                observation = _rejection(
                    tool_name,
                    f"tool_failures: 已连续 {consecutive_failures} 次工具失败，"
                    "请基于已有证据总结（final）或向用户澄清（clarify）",
                )
                state.observations.append(observation)
                self.events.emit(
                    "observation_added",
                    step=state.step,
                    text="连续失败",
                    payload={"summary": f"连续 {consecutive_failures} 次工具失败，请总结或澄清"},
                )
                rejected = True

            if rejected:
                consecutive_rejections += 1
                if consecutive_rejections >= 6:
                    state.status = "failed"
                    state.error = "convergence_stuck: 模型连续提出被拒绝的提案"
                    self.events.emit("error", step=state.step, text=state.error)
                    return TurnLoopResult(state=state)
                continue

            consecutive_rejections = 0

            call = ActionCall(
                action_id=f"act_{state.step + 1}",
                name=tool_name,
                arguments=proposal.arguments or {},
                step=state.step + 1,
            )
            self.events.emit("action_proposed", step=state.step, payload={"name": call.name})
            self.events.emit("action_validated", step=state.step, payload={"name": call.name})
            self.events.emit("tool_started", step=state.step, payload={"name": call.name})
            tool_t0 = self._clock()
            observation = await self._dispatcher.execute(call)
            tool_duration_ms = int((self._clock() - tool_t0) * 1000)
            self.events.emit("tool_finished", step=state.step,
                             payload={"name": call.name, "ok": observation.ok,
                                      "duration_ms": tool_duration_ms,
                                      "error": (observation.error or "")[:120]})
            state.actions.append(call)
            state.observations.append(observation)
            state.step += 1
            tool_attempts[tool_name] = tool_attempts.get(tool_name, 0) + 1
            consecutive_failures = 0 if observation.ok else consecutive_failures + 1

            if tool_name == "workspace.write" and observation.ok:
                self.events.emit("plan_updated", step=state.step, payload={"name": tool_name})

            summary = ""
            if observation.ok:
                data = observation.data
                summary = str(data)[:120] if not isinstance(data, dict) else str(data.get("summary") or data)[:120]
            else:
                summary = observation.error or "工具失败"
            self.events.emit(
                "observation_added",
                step=state.step,
                text="已获得结果" if observation.ok else "工具失败",
                payload={"summary": summary},
            )

        state.status = "failed"
        state.error = "max_steps"
        self.events.emit("error", step=state.step, text="步数用完")
        return TurnLoopResult(state=state)
