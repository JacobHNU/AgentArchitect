"""E4：ModelRequest 生命周期。

六个阶段：
1. 预检查：步数是否还有预算；
2. 构建上下文：把应用状态投影成模型可读视图；
3. 预算检查：输入字符数、调用次数；
4. 发送请求；
5. 校验输出：类型、结构、输出长度；
6. 失败处理：模型输出非法 → 请求级重试；工具失败 → 交给 observation。

`RequestRunner` 只包住“模型请求”，不执行工具。这样“模型输出非法”和
“工具执行失败”处在两条不同的恢复路径上。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .contracts import ActionProposal, LoopState
from .model import ModelAdapter
from .tools import ToolRegistry


class ModelRequestError(RuntimeError):
    """请求级失败：重试后模型仍未给出可用提案。"""


class RequestBudgetExceeded(ModelRequestError):
    """预算耗尽：调用次数、输入字符或输出字符超限。"""


@dataclass
class RequestBudget:
    max_model_calls: int = 12
    max_input_chars: int = 12000
    max_output_chars: int = 4000


@dataclass
class RequestStats:
    requests: int = 0
    retries: int = 0
    last_error: str | None = None


def _clip(value: Any, limit: int) -> Any:
    """把 observation 数据裁到适合放进上下文的长度。"""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…[truncated]"
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return text[:limit] + "…[truncated]"


def build_model_view(
    state: LoopState,
    registry: ToolRegistry,
    allowed: set[str] | None = None,
    observation_char_limit: int = 800,
) -> dict[str, Any]:
    """把 LoopState 投影成模型侧视图。

    - `tools`：只放当前调用方可见的工具，权限过滤发生在投影阶段；
    - `history`：只保留动作与 observation，不暴露内部状态字段；
    - `remaining_steps`：让模型知道还剩多少轮。
    """
    specs = registry.specs()
    if allowed is not None:
        specs = [spec for spec in specs if spec.name in allowed]

    history = []
    for call, observation in zip(state.actions, state.observations):
        history.append(
            {
                "step": call.step,
                "action_id": call.action_id,
                "action": call.name,
                "arguments": call.arguments,
                "observation": {
                    "ok": observation.ok,
                    "error": observation.error,
                    "data": _clip(observation.data, observation_char_limit),
                },
            }
        )

    return {
        "goal": state.goal,
        "step": state.step,
        "remaining_steps": max(0, state.max_steps - state.step),
        "tools": [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
                "side_effect": spec.side_effect,
                "timeout_s": spec.timeout_s,
            }
            for spec in specs
        ],
        "history": history,
    }


class RequestRunner:
    """可重试的模型请求层，实现 `ModelAdapter.propose` 协议。

    可以直接传给 `run_loop` / `run_flow`，循环本身不需要知道重试细节。
    """

    def __init__(
        self,
        model: ModelAdapter,
        registry: ToolRegistry,
        budget: RequestBudget | None = None,
        max_retries: int = 2,
        allowed: set[str] | None = None,
        observation_char_limit: int = 800,
    ):
        self.model = model
        self.registry = registry
        self.budget = budget or RequestBudget()
        self.max_retries = max_retries
        self.allowed = allowed
        self.observation_char_limit = observation_char_limit
        self.stats = RequestStats()

    def build_view(self, state: LoopState) -> dict[str, Any]:
        return build_model_view(
            state,
            self.registry,
            allowed=self.allowed,
            observation_char_limit=self.observation_char_limit,
        )

    def _check_call_budget(self) -> None:
        if self.stats.requests >= self.budget.max_model_calls:
            raise RequestBudgetExceeded(
                f"model_call_budget: {self.stats.requests}/{self.budget.max_model_calls}"
            )

    def _check_input_budget(self, view: dict[str, Any]) -> None:
        size = len(json.dumps(view, ensure_ascii=False, default=str))
        if size > self.budget.max_input_chars:
            raise RequestBudgetExceeded(
                f"input_budget: {size}/{self.budget.max_input_chars}"
            )

    async def propose(self, state: LoopState) -> ActionProposal:
        # 1. 预检查：循环是否已经用完步数
        if state.step >= state.max_steps:
            raise RequestBudgetExceeded(f"step_budget: {state.step}/{state.max_steps}")

        # 2/3. 构建上下文 + 输入预算
        view = self.build_view(state)
        self._check_input_budget(view)

        feedback: str | None = None
        last_error: str | None = None

        # 4. 发送请求；模型输出非法时重试，而不是把它当成工具失败
        for attempt in range(self.max_retries + 1):
            self._check_call_budget()
            self.stats.requests += 1
            try:
                proposal = await self.model.propose(state, feedback=feedback)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                # 5. 校验输出：类型与长度
                if not isinstance(proposal, ActionProposal):
                    last_error = f"invalid_proposal_type: {type(proposal).__name__}"
                else:
                    out_size = len(
                        json.dumps(proposal.model_dump(), ensure_ascii=False, default=str)
                    )
                    if out_size > self.budget.max_output_chars:
                        last_error = (
                            f"output_budget: {out_size}/{self.budget.max_output_chars}"
                        )
                    else:
                        return proposal

            self.stats.last_error = last_error
            if attempt < self.max_retries:
                self.stats.retries += 1
                feedback = (
                    f"上一次输出不可用：{last_error}。"
                    "请只返回 JSON，字段为 kind/action/arguments/answer/thought。"
                )

        # 6. 请求级失败：交给循环记为 model_error
        raise ModelRequestError(
            f"model_output_invalid after {self.max_retries + 1} attempts: {last_error}"
        )
