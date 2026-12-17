"""B1：独立准备度函数——五维责任阶段检查与缺口条目；opt-in 生效。"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    PendingGap,
    PlanDraft,
    PlanStage,
    Requirement,
)
from src.code.plan_loop_agent.plan_mode import readiness_issues


def test_b1_readiness_legacy_sections_and_critical_questions():
    draft = PlanDraft(entries={"goal": {"目标": "做自助借书方案"}})
    issues = readiness_issues(draft=draft, unanswered_critical={"样本量是多少？"})
    assert issues == [
        "计划需要明确范围",
        "计划需要明确验收",
        "关键问题待回答：样本量是多少？",
    ]


def test_b1_readiness_requirement_needs_responsible_stage():
    draft = PlanDraft(entries={"goal": {"目标": "x", "范围": "y", "验收": "z"}})
    reqs = [Requirement(id="R4", text="80% 通过", kind="acceptance", status="confirmed")]
    assert readiness_issues(draft=draft, requirements=reqs) == ["需求 R4 缺少责任阶段"]
    stages = [PlanStage(id="S1", purpose="试点设计", requirement_ids=["R4"])]
    assert readiness_issues(draft=draft, requirements=reqs, stages=stages) == []


def test_b1_readiness_stage_refs_and_pending_gaps():
    draft = PlanDraft(entries={"goal": {"目标": "x", "范围": "y", "验收": "z"}})
    stages = [
        PlanStage(id="S1", purpose="a", requirement_ids=["R9"]),
        PlanStage(id="S2", purpose="b", depends_on=["S9"]),
    ]
    gaps = [PendingGap(requirement_id="R5", field="minimum_sample_size",
                       blocks="结论")]
    issues = readiness_issues(draft=draft, stages=stages, pending_gaps=gaps)
    assert "阶段 S1 引用未知需求 R9" in issues
    assert "阶段 S2 依赖未知阶段：S9" in issues
    assert "待补字段：R5.minimum_sample_size（影响 结论）" in issues
