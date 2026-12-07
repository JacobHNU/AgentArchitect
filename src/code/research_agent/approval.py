"""E9：写工具审批、暂停与 checkpoint 恢复。

循环遇到需要审批的命令时：

1. 不执行工具，返回 `status="paused"` 和 `pending_action`；
2. 调用方把 `LoopState` 序列化成 checkpoint，保存到文件或数据库；
3. 人工决定后，用 `resume_loop` 从 checkpoint 恢复；
4. 批准则执行，拒绝则生成 `approval_rejected` observation，让模型改方案。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from .contracts import ActionCall, LoopState, Observation


def call_key(call: ActionCall) -> str:
    return json.dumps(
        {"name": call.name, "arguments": call.arguments},
        ensure_ascii=False,
        sort_keys=True,
    )


@dataclass
class ApprovalPolicy:
    """哪些工具需要审批，以及每个具体调用的决定。"""

    required_tools: set[str] = field(default_factory=set)
    decisions: dict[str, bool] = field(default_factory=dict)

    def requires(self, call: ActionCall) -> bool:
        return call.name in self.required_tools

    def key(self, call: ActionCall) -> str:
        return call_key(call)

    def decision(self, call: ActionCall) -> bool | None:
        return self.decisions.get(self.key(call))

    def decide(self, call: ActionCall, approved: bool) -> None:
        self.decisions[self.key(call)] = approved


def rejected_observation(call: ActionCall) -> Observation:
    return Observation(
        action_id=call.action_id,
        ok=False,
        error=f"approval_rejected: {call.name}",
        meta={"approval": "rejected", "tool": call.name},
    )


def save_checkpoint(state: LoopState) -> dict:
    """checkpoint 就是可 JSON 序列化的 LoopState。"""
    return state.model_dump()


def load_checkpoint(payload: dict) -> LoopState:
    return LoopState.model_validate(payload)
