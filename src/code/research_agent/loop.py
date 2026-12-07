"""显式 ReAct 循环：Action → Observation → 再提案。

E1：普通 while 版可运行。
E3：非法 action / 工具失败转 observation，不中断循环。
E10：最终答案的链接必须来自 observation。
"""

from __future__ import annotations

import json
import re

from .approval import ApprovalPolicy, rejected_observation
from .contracts import ActionCall, ActionProposal, LoopState, Observation
from .dispatcher import Dispatcher
from .model import ModelAdapter

URL_RE = re.compile(
    r"https?://[^\s\)\]\}>,，。；：、！？）】」』》〉]+"
)


def extract_urls(text: str) -> list[str]:
    urls = []
    for match in URL_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:'\"").rstrip("）】」』》〉").rstrip("/")
        if cleaned and cleaned not in urls:
            urls.append(cleaned)
    return urls


def _collect_urls(value) -> set[str]:
    found: set[str] = set()
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            found.add(value.rstrip("/"))
    elif isinstance(value, dict):
        for item in value.values():
            found |= _collect_urls(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            found |= _collect_urls(item)
    return found


def validate_final(
    answer: str | None,
    observations: list[Observation],
    require_citations: bool = True,
) -> list[str]:
    if not answer:
        return ["final_answer_empty"]

    if not require_citations:
        return []

    urls = extract_urls(answer)
    if not urls:
        return ["final_answer_missing_citations"]

    allowed: set[str] = set()
    for observation in observations:
        allowed |= _collect_urls(observation.data)

    missing = [url for url in urls if url not in allowed]
    if missing:
        return [f"citation_not_in_observations: {url}" for url in missing]
    return []


def proposal_signature(proposal: ActionProposal) -> str:
    return json.dumps(
        {"name": proposal.action, "arguments": proposal.arguments},
        ensure_ascii=False,
        sort_keys=True,
    )


async def _resolve_approval(
    call: ActionCall,
    approved: bool,
    dispatcher: Dispatcher,
) -> Observation:
    if not approved:
        return rejected_observation(call)
    observation = await dispatcher.execute(call)
    observation.meta = {**observation.meta, "approval": "approved"}
    return observation


async def run_loop(
    goal: str,
    model: ModelAdapter,
    dispatcher: Dispatcher,
    max_steps: int = 6,
    require_citations: bool = True,
    approval: ApprovalPolicy | None = None,
    state: LoopState | None = None,
) -> LoopState:
    state = state or LoopState(goal=goal, max_steps=max_steps)
    last_signature: str | None = None

    # E9：从未完成的审批点恢复
    if state.pending_action is not None:
        if approval is None:
            raise ValueError("恢复暂停状态需要 ApprovalPolicy")
        call = state.pending_action
        decision = approval.decision(call)
        if decision is None:
            return state
        observation = await _resolve_approval(call, decision, dispatcher)
        state.actions.append(call)
        state.observations.append(observation)
        state.step += 1
        state.pending_action = None
        state.status = "running"

    while state.step < state.max_steps:
        try:
            proposal = await model.propose(state)
        except Exception as exc:
            state.status = "failed"
            state.error = f"model_error: {type(exc).__name__}: {exc}"
            return state

        if proposal.kind == "final":
            errors = validate_final(proposal.answer, state.observations, require_citations)
            if errors:
                state.status = "failed"
                state.error = "; ".join(errors)
                return state
            state.status = "final"
            state.final_answer = proposal.answer
            return state

        signature = proposal_signature(proposal)
        if signature == last_signature:
            state.status = "failed"
            state.error = "repeated_action"
            return state
        last_signature = signature

        call = ActionCall(
            action_id=f"act_{state.step + 1}",
            name=proposal.action or "",
            arguments=proposal.arguments or {},
            step=state.step + 1,
        )
        if approval is not None and approval.requires(call):
            decision = approval.decision(call)
            if decision is None:
                state.status = "paused"
                state.pending_action = call
                return state
            observation = await _resolve_approval(call, decision, dispatcher)
        else:
            observation = await dispatcher.execute(call)
        state.actions.append(call)
        state.observations.append(observation)
        state.step += 1

    state.status = "failed"
    state.error = "max_steps"
    return state


async def resume_loop(
    state: LoopState,
    approved: bool,
    model: ModelAdapter,
    dispatcher: Dispatcher,
    approval: ApprovalPolicy | None = None,
    require_citations: bool = True,
) -> LoopState:
    """E9：用人工决定恢复暂停的循环。"""
    call = state.pending_action
    if call is None:
        raise ValueError("state 没有待审批的 pending_action")

    policy = approval or ApprovalPolicy(required_tools={call.name})
    policy.decide(call, approved)
    return await run_loop(
        state.goal,
        model,
        dispatcher,
        max_steps=state.max_steps,
        require_citations=require_citations,
        approval=policy,
        state=state,
    )
