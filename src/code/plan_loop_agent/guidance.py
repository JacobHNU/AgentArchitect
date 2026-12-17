"""P1/D6（N2）：软指引 + 进度账本——防死循环的三条规则落点。

三条规则：
1. 重复签名拒绝：``signature`` 稳定摘要，内层 ReAct 用 seen 集合拒绝重复动作；
2. 连续 K 步无进展换策略：``ProgressLedger.no_progress_streak`` + ``escalate``；
3. 两层预算：外层 ``LoopConfig.max_rounds``（loop.py）与内层
   ``Task.max_steps / Task.budget_s``（react.py）各自独立持有。

Guidance 是"给模型看的软便条"，ProgressLog 是"程序记的硬账"——
模型不能自己声明 made_progress，必须由状态变化判定。
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from pydantic import BaseModel

from .contracts import (
    Guidance,
    ProgressLog,
    ReactState,
    ReviewVerdict,
    Task,
    TaskBoard,
    stable_signature,
)

NO_PROGRESS_LIMIT = 2   # K：连续 N 步无进展 → 换策略提示


class ProgressLedger(BaseModel):
    """进度账本：持有逐条 ProgressLog、无进展连击与已见签名。"""

    entries: list[ProgressLog] = []
    no_progress_streak: int = 0
    seen_signatures: list[str] = []

    def append(self, log: ProgressLog) -> None:
        """记一步；有进展清零连击，无进展加一，签名去重。"""
        self.entries.append(log)
        if log.made_progress:
            self.no_progress_streak = 0
        else:
            self.no_progress_streak += 1
        if log.signature and log.signature not in self.seen_signatures:
            self.seen_signatures.append(log.signature)

    def has_signature(self, sig: str) -> bool:
        return sig in self.seen_signatures

    @property
    def steps(self) -> int:
        return len(self.entries)


def _as_ledger(ledger: Any) -> ProgressLedger | None:
    if isinstance(ledger, ProgressLedger):
        return ledger
    return None


def signature(task_id: str, action: str, args: dict[str, Any], draft: str) -> str:
    """N2/D7：稳定签名——同一任务/动作/参数/草稿反复出现即判为原地打转。"""
    return stable_signature(task_id, action, args, draft)


def build_guidance(
    board: TaskBoard,
    task: Task,
    ledger: Any = None,
    *,
    overall_goal: str = "",
    plan_document: str = "",
    budget_left: float = 120.0,
) -> Guidance:
    """基于计划书/任务/上游摘要/剩余工作/预算生成 9 字段 Guidance。

    P2-7：``budget_left`` 统一为**次数口径**的剩余预算——外层 Loop 传剩余轮数，
    内层 ReAct 传剩余步数；秒级时间预算不进 Guidance（由 ReAct 内部判定）。
    """
    upstream: list[str] = []
    for dep_id in task.depends_on:
        dep = board.task(dep_id)
        content = str(board.slots.get(dep.result_slot) or "").strip()
        upstream.append(f"{dep.title}：{content[:120] or '（未产出）'}")
    remaining = [
        f"{t.id} {t.title}（{t.status}）"
        for t in board.tasks
        if t.status not in ("done", "blocked") and t.id != task.id
    ]
    goal = overall_goal.strip() or board.goal.strip() or task.title
    why_now = (
        f"当前里程碑 {task.id} 尚未完成，且它是本轮唯一被程序选中的任务"
    )
    strategy = "先核对上方 done_when，再写草稿；submit 前用 check_done_when 自检"
    avoid = "不要跨任务、不要声称外部动作已完成、不要重复同一签名"
    guide = Guidance(
        overall_goal=goal[:300],
        current_milestone=f"{task.id} {task.title}",
        why_now=why_now,
        done_when="；".join(task.minimum_done_when or task.done_when) or "；".join(task.done_when),
        upstream_summary="；".join(upstream) or "（无上游）",
        remaining_work="；".join(remaining) or "（本任务为最后一项）",
        suggested_strategy=strategy,
        avoid=avoid,
        budget_left=float(budget_left),
    )
    led = _as_ledger(ledger)
    if led is not None and led.no_progress_streak >= NO_PROGRESS_LIMIT:
        guide = escalate(guide, led)
    if plan_document.strip():
        guide.overall_goal = f"{guide.overall_goal}｜计划书要点：{plan_document.strip()[:160]}"
    return guide


def judge_progress(
    state: ReactState,
    board: TaskBoard,
    *,
    previous_draft: str = "",
    previous_observations: int = 0,
    signature_value: str = "",
    evidence: str = "",
) -> ProgressLog:
    """程序判定这一步有没有前进（不采信模型自报）。"""
    draft_grew = len(state.draft.strip()) > len(previous_draft.strip())
    observed_more = len(state.observations) > previous_observations
    slot_filled = bool(board.slots.get(_slot_of(board, state.task_id)))
    submitted = state.status == "submitted"
    # P3-4：词表与 react 的 read_upstream 成功证据文案（含「读到」）对齐，
    # 被拒绝的 read_upstream 文案不含该词、不会误判为进展。
    evidence_grew = bool(evidence) and any(
        word in evidence for word in ("通过", "已写入", "补丁", "完成", "读到")
    )
    made = draft_grew or observed_more or slot_filled or submitted or evidence_grew
    return ProgressLog(
        step=state.step,
        task_id=state.task_id,
        action=evidence or "step",
        evidence=evidence or f"草稿 {len(state.draft)} 字，观察 {len(state.observations)} 条",
        made_progress=made,
        signature=signature_value,
    )


def _slot_of(board: TaskBoard, task_id: str) -> str:
    try:
        return board.task(task_id).result_slot
    except KeyError:
        return ""


def escalate(guide: Guidance, ledger: Any) -> Guidance:
    """无进展连击到 K 步：换策略提示（软指引，不替模型执行）。"""
    streak = ledger.no_progress_streak if _as_ledger(ledger) else NO_PROGRESS_LIMIT
    note = (
        f"已连续 {streak} 步无实质进展：不要重复已试过的签名，"
        "改用 check_done_when 定位缺口，或直接 submit/ask_user"
    )
    updated = guide.model_copy(deep=True)
    if note not in updated.suggested_strategy:
        updated.suggested_strategy = f"{updated.suggested_strategy}；{note}"
    if "重复签名" not in updated.avoid:
        updated.avoid = f"{updated.avoid}；换策略优先，避免原地打转"
    return updated


def grade_progress(verdict: ReviewVerdict, task: Task, board: TaskBoard) -> ProgressLog:
    """把外层验收结果也记进账本：pass 算进展，retryable/fatal 不算。"""
    made = verdict.kind == "pass"
    return ProgressLog(
        step=0,
        task_id=task.id,
        action=f"verify:{verdict.kind}",
        evidence=verdict.feedback or f"槽位 {task.result_slot}：{verdict.kind}",
        made_progress=made,
        signature=signature(task.id, "verify", {"kind": verdict.kind}, ""),
    )


def remaining_from(board: TaskBoard) -> Sequence[str]:
    """辅助：返回未完成/未阻塞任务的可读列表（供测试与日志）。"""
    return [f"{t.id} {t.title}" for t in board.tasks
            if t.status not in ("done", "blocked")]
