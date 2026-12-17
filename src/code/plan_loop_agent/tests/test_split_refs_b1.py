"""B1：拆解引用校验、需求覆盖检查、验收项编号。

零凭据离线；不发起模型请求（直接测程序校验函数与 payload 组装的纯逻辑部分）。
"""
from __future__ import annotations

import pytest

from src.code.plan_loop_agent.contracts import (
    AcceptanceItem,
    PlanContext,
    PlanStage,
    Requirement,
    Task,
)
from src.code.plan_loop_agent.task_board import (
    _DraftTask,
    _assign_acceptance_ids,
    _validate_requirement_refs,
)
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def _plan_with(requirements=(), stages=()) -> PlanContext:
    return PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u",
                       document="# 计划", ready=True,
                       requirements=list(requirements), stages=list(stages))


def test_b1_unknown_requirement_ref_rejected_with_ids():
    plan = _plan_with(requirements=[Requirement(id="R1", text="覆盖原文")])
    bad = [_DraftTask(title="t", deliverable="d", done_when=["c"],
                      result_slot="goal", requirement_ids=["R9"])]
    with pytest.raises(ValueError) as exc:
        _validate_requirement_refs(bad, plan)
    assert "R9" in str(exc.value) and "T1" in str(exc.value)


def test_b1_unknown_stage_ref_rejected():
    plan = _plan_with(stages=[PlanStage(id="S1", purpose="a")])
    bad = [_DraftTask(title="t", deliverable="d", done_when=["c"],
                      result_slot="goal", stage_id="S9")]
    with pytest.raises(ValueError) as exc:
        _validate_requirement_refs(bad, plan)
    assert "S9" in str(exc.value) and "T1" in str(exc.value)


def test_b1_required_requirement_must_be_covered():
    plan = _plan_with(requirements=[Requirement(id="R1", text="覆盖原文",
                                                severity="required")])
    good = [_DraftTask(title="t", deliverable="d", done_when=["c"],
                       result_slot="goal", requirement_ids=["R1"])]
    _validate_requirement_refs(good, plan)          # 不抛
    bad = [_DraftTask(title="t", deliverable="d", done_when=["c"], result_slot="goal")]
    with pytest.raises(ValueError) as exc:
        _validate_requirement_refs(bad, plan)
    assert "R1" in str(exc.value)


def test_b1_open_or_optional_requirements_not_enforced():
    plan = _plan_with(requirements=[
        Requirement(id="R1", text="待定样本量", status="open"),
        Requirement(id="R2", text="可选风格", severity="optional"),
    ])
    drafts = [_DraftTask(title="t", deliverable="d", done_when=["c"], result_slot="goal")]
    _validate_requirement_refs(drafts, plan)        # open/optional 不强制覆盖


def test_b1_no_requirements_is_noop():
    drafts = [_DraftTask(title="t", deliverable="d", done_when=["c"],
                         result_slot="goal", requirement_ids=["R999"])]
    _validate_requirement_refs(drafts, None)        # 旧路径（无 plan）直接放行
    _validate_requirement_refs(drafts, _plan_with())


def test_b1_assign_acceptance_ids_stable_per_task():
    tasks = [Task(id="T3", title="t", deliverable="d", done_when=["c"], result_slot="s",
                  acceptance_items=[AcceptanceItem(text="包含回滚预案", requirement_id="R1"),
                                    AcceptanceItem(id="T3-A2", text="分母正确",
                                                   level="target")])]
    _assign_acceptance_ids(tasks)
    assert [a.id for a in tasks[0].acceptance_items] == ["T3-A1", "T3-A2"]
