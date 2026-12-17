"""P1/D10（N3–N6）：四层兜底——带缺口组装、分级验收、任务板自适应、重规划。

质量三级（full/partial/blocked）的判定集中在本模块的 ``classify_quality``；
组装正文复用 P0 已有的 ``pipeline.assemble_with_gaps``，不重复实现。

``should_replan`` 两条路径：
① 计划方向变化 / blocked 比例过高 → 回 Plan 重新生成（path="plan_to_plan"）；
② fatal 违规 / 停滞 → 回退任务板修正（path="replan_board"）。
是否真的重规划由调用方（pipeline）控制，程序不静默改用户确认过的计划。
"""

from __future__ import annotations

from typing import Any, Literal

from .contracts import LoopReport, ReviewVerdict, Task, TaskBoard

Quality = Literal["full", "partial", "blocked"]


def classify_quality(board: TaskBoard, *, template: Any = None,
                     gaps: list[str] | None = None,
                     keys: list[str] | None = None) -> Quality:
    """N3：质量三级集中判定（唯一判定源；template 为 D12–D13 预留）。

    P3-2：``pipeline.assemble_with_gaps`` 也调用本函数（传 ``keys`` 参与判定的
    有序槽位键），避免两处各判一套口径。``keys`` 为 None 时取 ``board.slots``。
    """
    del template, gaps
    judged = list(keys) if keys is not None else list(board.slots)
    total = len(judged)
    filled = sum(1 for key in judged if board.slots.get(key))
    if filled == total and all(t.status in ("done", "blocked") for t in board.tasks):
        return "full"
    if filled > 0 or any(t.status == "done" for t in board.tasks):
        return "partial"
    return "blocked"


def finished(board: TaskBoard, ledger: Any = None) -> tuple[bool, str]:
    """全局收敛判定：必需槽位填满 / 全终态 / 预算或停滞（由调用方给原因）。"""
    del ledger
    if all(t.status in ("done", "blocked") for t in board.tasks):
        return True, classify_quality(board)
    if all(t.status == "done" for t in board.tasks):
        return True, "full"
    return False, ""


def grade_verdict(task: Task, output: Any, verdict: ReviewVerdict) -> ReviewVerdict:
    """N4：minimum 达标即交付，target 不达只标注（不改 required 语义）。"""
    if verdict.kind != "pass":
        return verdict
    checks = {
        str(c.get("criterion", "")): c.get("met") is True
        for c in getattr(output, "self_check", [])
    }
    minimum = task.minimum_done_when or task.done_when
    target = task.target_done_when or []
    min_unmet = [c for c in minimum if c not in checks or not checks[c]]
    if min_unmet:
        return ReviewVerdict(
            kind="retryable",
            feedback=f"及格线 minimum_done_when 未满足：{'；'.join(min_unmet)}",
        )
    target_unmet = [c for c in target if c not in checks or not checks[c]]
    if target_unmet:
        annotated = verdict.model_copy(deep=True)
        annotated.feedback = f"可交付；理想线 target_done_when 未达（仅标注）：{'；'.join(target_unmet)}"
        return annotated
    return verdict


def assemble_with_gaps(*args: Any, **kwargs: Any) -> Any:
    """N3：复用 P0 的 assemble_with_gaps（延迟导入避免 pipeline ↔ fallback 环）。"""
    from .pipeline import assemble_with_gaps as p0_assemble

    return p0_assemble(*args, **kwargs)


def _replan_count(ledger: Any) -> int:
    if ledger is None:
        return 0
    direct = getattr(ledger, "replan_count", None)
    if isinstance(direct, int):
        return direct
    logs = getattr(ledger, "logs", None) or []
    return sum(1 for log in logs if "replan" in getattr(log, "note", "").lower())


def _log_notes(ledger: Any) -> list[str]:
    if ledger is None:
        return []
    notes = [str(v) for v in (getattr(ledger, "violations", None) or [])]
    for log in (getattr(ledger, "logs", None) or []):
        notes.append(str(getattr(log, "note", "")))
    entries = getattr(ledger, "entries", None) or []
    for log in entries:
        notes.append(str(getattr(log, "evidence", "")))
    return notes


def should_replan(board: TaskBoard, ledger: Any = None,
                  max_replan: int = 1) -> tuple[bool, str, str]:
    """N6：返回 (是否重规划, 路径, 原因)。路径 plan_to_plan / replan_board。"""
    if max_replan <= 0:
        return False, "", "max_replan=0，禁止重规划"
    used = _replan_count(ledger)
    if used >= max_replan:
        return False, "", f"已达重规划上限 {max_replan}"

    notes = _log_notes(ledger)
    if any("方向变化" in n or "scope_change" in n for n in notes):
        return True, "plan_to_plan", "计划方向变化，回 Plan 重新生成"
    if any("stall" in n or "停滞" in n for n in notes):
        return True, "replan_board", "停滞触顶，回退任务板重拆"

    violations = getattr(ledger, "violations", None) or []
    if violations:
        return True, "replan_board", f"存在 {len(violations)} 条 fatal 违规，回退任务板修正"

    total = len(board.tasks)
    blocked = sum(1 for t in board.tasks if t.status == "blocked")
    if total and blocked / total >= 0.5:
        return True, "plan_to_plan", f"blocked 比例 {blocked}/{total} 过高，回 Plan 重新生成"
    return False, "", "无需重规划"


def revise_board(board: TaskBoard, reason: str) -> TaskBoard:
    """L3/N6 路径②：回退任务板修正——fatal 任务改为"只写方案"并重派。"""
    revised = board.model_copy(deep=True)
    for task in revised.tasks:
        if task.status != "blocked":
            continue
        if "方案" not in task.title and "建议" not in task.title:
            task.title = f"{task.title}（仅写方案，不执行）"
        if not any("正文只写方案" in item for item in task.done_when):
            task.done_when = ["正文只写方案，不声称外部动作已完成"] + task.done_when
        task.status = "pending"
        task.attempts = 0
        task.last_feedback = f"任务板已修正：{reason}"
        task.review_note = ""
        revised.slots[task.result_slot] = None
        revised.summaries.pop(task.result_slot, None)
    return revised


def annotate_replan(report: LoopReport, path: str, reason: str) -> None:
    """把重规划留痕写进 LoopReport（状态由程序持有，可追溯）。"""
    report.replan_count += 1
    report.replan_reason = f"{path}:{reason}"
