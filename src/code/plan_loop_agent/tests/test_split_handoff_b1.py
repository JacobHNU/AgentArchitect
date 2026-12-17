"""B1：逐条款复核条件、measure 数值程序核对、结构化拆解缺口。"""
from __future__ import annotations

import pytest

from src.code.plan_loop_agent.contracts import (
    PlanContext,
    Requirement,
    RequirementMeasure,
    Task,
    TaskBoard,
)
from src.code.plan_loop_agent.task_board import (
    SplitValidationError,
    _check_measure_surface,
    _requirements_handoff_conditions,
)
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def _board_with(text: str, requirement_ids=("R4",)) -> TaskBoard:
    task = Task(id="T1", title="试点设计", deliverable=text, done_when=[text],
                result_slot="acceptance", requirement_ids=list(requirement_ids))
    return TaskBoard(tasks=[task])


def _plan_with_measure() -> PlanContext:
    return PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u", document="# c",
                       requirements=[Requirement(
                           id="R4", text="至少 80% 的首次夜间到访者无需人工协助完成自助借书",
                           kind="acceptance", status="confirmed",
                           measure=RequirementMeasure(operator=">=", value=80, unit="%"))])


def test_b1_measure_surface_missing_is_gap_present_ok():
    plan = _plan_with_measure()
    gaps = _check_measure_surface(_board_with("写清楚试点目标"), plan)
    assert gaps == [{"requirement_id": "R4", "task_id": "T1",
                     "reason": "measure 未在任务中呈现"}]
    assert _check_measure_surface(_board_with("达到 80% 通过率"), plan) == []


def test_b1_measure_surface_rejects_substring_neighbors():
    """B1 审查修复：80 不得被 800/1800/0.80 蒙混（词边界锚定）。"""
    plan = _plan_with_measure()
    for noisy in ("统计预算 800 元的清单", "覆盖 1800 人次的登记", "完成 0.80 的换算"):
        assert _check_measure_surface(_board_with(noisy), plan) == [
            {"requirement_id": "R4", "task_id": "T1", "reason": "measure 未在任务中呈现"}
        ], noisy


def test_b1_measure_surface_skips_open_and_unrelated():
    plan = _plan_with_measure()
    plan.requirements[0].status = "open"
    assert _check_measure_surface(_board_with("写清楚试点目标"), plan) == []
    assert _check_measure_surface(
        _board_with("写清楚试点目标", requirement_ids=()), plan) == []


def test_b1_handoff_conditions_include_measure_details():
    plan = _plan_with_measure()
    conditions = _requirements_handoff_conditions(_board_with("达到 80% 通过率"), plan)
    assert conditions and all("R4" in c for c in conditions)


def test_b1_split_validation_error_carries_gaps():
    exc = SplitValidationError("拆任务失败", gaps=[
        {"requirement_id": "R4", "task_id": "T1", "reason": "measure 未在任务中呈现"}])
    assert isinstance(exc, RuntimeError) and exc.gaps[0]["requirement_id"] == "R4"
    assert SplitValidationError("无结构化缺口").gaps == []
