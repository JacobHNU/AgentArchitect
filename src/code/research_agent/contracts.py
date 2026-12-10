"""06 课：ReAct 回路的应用级契约。"""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

THOUGHT_MAX_CHARS = 240


class ActionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thought: str = Field(default="", max_length=THOUGHT_MAX_CHARS)
    # 11 课新增 "clarify"：向用户澄清（问题文本放 answer）；06 的 action / final 语义不变
    kind: Literal["action", "final", "clarify"]
    action: str | None = None
    arguments: dict[str, Any] | None = None
    answer: str | None = None

    @model_validator(mode="after")
    def check_shape(self):
        if self.kind == "action":
            if not self.action or self.arguments is None:
                raise ValueError("kind=action 需要 action 和 arguments")
        if self.kind == "final" and not self.answer:
            raise ValueError("kind=final 需要 answer")
        if self.kind == "clarify" and not self.answer:
            raise ValueError("kind=clarify 需要 answer（澄清问题）")
        return self


class ActionCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str
    name: str
    arguments: dict[str, Any]
    step: int
    provider_call_id: str | None = None


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str
    ok: bool
    data: Any | None = None
    error: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class LoopState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(default_factory=lambda: uuid4().hex)
    goal: str
    step: int = 0
    max_steps: int = 6
    actions: list[ActionCall] = Field(default_factory=list)
    observations: list[Observation] = Field(default_factory=list)
    status: Literal["running", "final", "failed", "paused"] = "running"
    final_answer: str | None = None
    error: str | None = None
    # E9：等待人工审批的命令；checkpoint 序列化后仍可恢复
    pending_action: ActionCall | None = None
