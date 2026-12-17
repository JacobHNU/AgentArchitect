"""B1：需求/阶段提议应用、答复回填、版本递增、预算重估、重复追问阻塞。

零凭据离线；requester 用 PlanRoundOutput 包装的按序输出。
"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    PlanRoundOutput,
    Requirement,
    RequirementMeasure,
    RequirementOp,
    StageOp,
)
from src.code.plan_loop_agent.plan_mode import (
    PlanModeSession,
    apply_requirement_ops,
    apply_stage_ops,
)
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def test_b1_apply_requirement_ops_add_assigns_ids_and_defaults():
    reqs: list[Requirement] = []
    applied, rejected = apply_requirement_ops(reqs, [
        RequirementOp(action="add", text="至少 80% 的首次夜间到访者自助借书",
                      kind="acceptance", source_refs=["clarification:Q2"],
                      measure=RequirementMeasure(operator=">=", value=80, unit="%")),
    ], user_confirmed=False)
    assert not rejected and len(applied) == 1
    assert reqs[0].id == "R1" and reqs[0].status == "assumed"   # 澄清来源默认 assumed
    apply_requirement_ops(reqs, [
        RequirementOp(action="add", text="不改借阅系统", source_refs=["user_text"])],
        user_confirmed=False)
    assert reqs[1].id == "R2" and reqs[1].status == "confirmed"  # 原文明确条款可直接确认


def test_b1_apply_requirement_ops_update_confirm_rules():
    reqs = [Requirement(id="R1", text="80% 通过", status="assumed")]
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="confirm", id="R1")], user_confirmed=False)
    assert rejected and reqs[0].status == "assumed"        # 无用户确认不得提升
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="confirm", id="R1")], user_confirmed=True)
    assert not rejected and reqs[0].status == "confirmed"
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R9", text="x")], user_confirmed=True)
    assert rejected and "R9" in rejected[0]
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R1", field="measure.denominator",
                             field_value="试点期间首次夜间到访者")], user_confirmed=False)
    assert not rejected
    assert reqs[0].measure is not None
    assert reqs[0].measure.denominator == "试点期间首次夜间到访者"


def test_b1_apply_stage_ops_ids_and_updates():
    from src.code.plan_loop_agent.contracts import PlanStage
    stages: list[PlanStage] = []
    applied, rejected = apply_stage_ops(stages, [
        StageOp(action="add", purpose="定义范围与交接", requirement_ids=["R1"],
                expected_artifacts=["scope"], exit_criteria=["范围与工件契约成文"])])
    assert not rejected and stages[0].id == "S1"
    applied, rejected = apply_stage_ops(stages, [
        StageOp(action="update", id="S1", purpose="定义范围、交接与验收")])
    assert not rejected and stages[0].purpose.startswith("定义范围")
    applied, rejected = apply_stage_ops(stages, [
        StageOp(action="update", id="S9", purpose="x")])
    assert rejected and "S9" in rejected[0]


def test_b1_session_revision_increments_on_accepted_ops():
    class Fake:
        progress = None

        def __init__(self, outputs):
            self.outputs = outputs

        def request(self, **kwargs):
            raw = self.outputs.pop(0)
            if isinstance(raw, dict):
                return PlanRoundOutput.model_validate(raw)
            return raw

    session = PlanModeSession("做方案", Fake([
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "x", "范围": "y", "验收": "z"}}],
         "is_plan_completed": False, "ask_user": [],
         "requirement_ops": [{"action": "add", "text": "覆盖原文范围",
                              "source_refs": ["user_text"]}],
         "stage_ops": [{"action": "add", "purpose": "定义范围",
                        "requirement_ids": ["R1"], "expected_artifacts": ["scope"]}]},
        {"edit_plan_draft_ops": [], "is_plan_completed": True, "ask_user": []},
    ]), template=PRODUCT_DESIGN_TEMPLATE)
    session.step(lambda questions: {})
    assert session.revision == 2                       # 草稿+条款+阶段同轮接受只递增 1
    assert session.requirements[0].id == "R1"
    assert session.stages[0].id == "S1"
    session.step(lambda questions: {})
    assert session.revision == 2                       # 无接受修改不再递增
    assert session.completed and session.plan_state == "plan_ready"


def test_b1_answer_backfill_promotes_and_creates_gap():
    question = "能够作出正式达标结论的最低样本量是多少？"
    outputs = [
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "x", "范围": "y", "验收": "z"}}],
         "is_plan_completed": False, "ask_user": [{
             "question": question,
             "suggestion": [{"suggest_answer": "300", "suggest_reason": "常见口径",
                             "recommand": True}],
             "why": "无样本量不能下结论",
             "requirement_id": "R5", "field": "minimum_sample_size"}],
         "requirement_ops": [{"action": "add", "id": "R5",
                              "text": "能够作出正式达标结论的最低样本量",
                              "kind": "acceptance", "status": "open"}]},
        {"edit_plan_draft_ops": [], "is_plan_completed": False, "ask_user": [{
            "question": question,
            "suggestion": [{"suggest_answer": "300", "suggest_reason": "常见口径",
                            "recommand": True}],
            "requirement_id": "R5", "field": "minimum_sample_size"}],
         "stage_ops": [{"action": "add", "id": "S1", "purpose": "试点设计与观测",
                        "requirement_ids": ["R5"]}]},
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "acceptance",
                                  "content": {"验收": "正式结论须满足最低样本量 300"}}],
         "is_plan_completed": True, "ask_user": []},
    ]

    class Fake:
        progress = None

        def __init__(self):
            self.outputs = list(outputs)

        def request(self, **kwargs):
            return PlanRoundOutput.model_validate(self.outputs.pop(0))

    session = PlanModeSession("做方案", Fake(), template=PRODUCT_DESIGN_TEMPLATE)
    # 第 1 轮：问题未答 → 按假设收口 + 登记 PendingGap
    session.step(lambda questions: {})
    assert session.pending_gaps and session.pending_gaps[0].requirement_id == "R5"
    assert session.pending_gaps[0].field == "minimum_sample_size"
    assert session.pending_gaps[0].blocks == "无样本量不能下结论"
    assert session.pending_gaps[0] in session.pending_gaps
    gap_before = len(session.pending_gaps)
    # 第 2 轮：同一问题用户作答「300」→ 回填、提升 confirmed、清除缺口
    session.step(lambda questions: {question: "300"})
    assert len(session.pending_gaps) == gap_before - 1
    r5 = session.requirements[0]
    assert r5.id == "R5" and r5.status == "confirmed"
    assert "300" in r5.text and r5.text.startswith("能够作出正式达标结论的最低样本量")
    assert any(s.kind == "user" and s.requirement_id == "R5"
               for s in session.answer_sources)
    session.step(lambda questions: {})
    assert session.completed
