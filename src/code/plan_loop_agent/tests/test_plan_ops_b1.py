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
    applied, rejected, touched = apply_requirement_ops(reqs, [
        RequirementOp(action="add", text="至少 80% 的首次夜间到访者自助借书",
                      kind="acceptance", source_refs=["clarification:Q2"],
                      measure=RequirementMeasure(operator=">=", value=80, unit="%")),
    ], user_confirmed=False)
    assert not rejected and len(applied) == 1 and touched == set()
    assert reqs[0].id == "R1" and reqs[0].status == "assumed"   # 澄清来源默认 assumed
    apply_requirement_ops(reqs, [
        RequirementOp(action="add", text="不改借阅系统", source_refs=["user_text"])],
        user_confirmed=False)
    assert reqs[1].id == "R2" and reqs[1].status == "confirmed"  # 原文明确条款可直接确认


def test_b1_apply_requirement_ops_update_confirm_rules():
    reqs = [Requirement(id="R1", text="80% 通过", status="assumed")]
    applied, rejected, touched = apply_requirement_ops(
        reqs, [RequirementOp(action="confirm", id="R1")], user_confirmed=False)
    assert rejected and reqs[0].status == "assumed" and touched == set()  # 被拒不进 touched
    applied, rejected, touched = apply_requirement_ops(
        reqs, [RequirementOp(action="confirm", id="R1")], user_confirmed=True)
    assert not rejected and reqs[0].status == "confirmed" and touched == {"R1"}
    applied, rejected, touched = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R9", text="x")], user_confirmed=True)
    assert rejected and "R9" in rejected[0] and touched == set()
    applied, rejected, touched = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R1", field="measure.denominator",
                             field_value="试点期间首次夜间到访者")], user_confirmed=False)
    assert not rejected and touched == {"R1"}
    assert reqs[0].measure is not None
    assert reqs[0].measure.denominator == "试点期间首次夜间到访者"


def test_b1_touched_ids_exact_no_prefix_collision():
    """B1 审查修复：R1/R10 前缀碰撞不得误清缺口；被拒 op 不得进 touched。"""
    from src.code.plan_loop_agent.contracts import PendingGap
    reqs = [Requirement(id=f"R{i}", text=f"条款{i}") for i in range(1, 12)]
    gaps = [PendingGap(requirement_id="R1", field="answer", blocks="")]
    ops = [
        RequirementOp(action="confirm", id="R1"),          # 无用户确认 → 被拒
        RequirementOp(action="update", id="R10", text="条款10 修订"),
    ]
    applied, rejected, touched = apply_requirement_ops(reqs, ops, user_confirmed=False)
    assert touched == {"R10"}                                # 精确匹配，不含 R1
    assert any("R1 确认被拒" in r for r in rejected)
    session_gaps = [g for g in gaps if g.requirement_id not in touched]
    assert len(session_gaps) == 1                            # R1 的缺口保留


def test_b1_measure_value_non_numeric_rejected_not_applied():
    reqs = [Requirement(id="R1", text="80% 通过", status="confirmed",
                        measure=RequirementMeasure(operator=">=", value=80, unit="%"))]
    applied, rejected, touched = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R1", field="measure.value",
                             field_value="八百")], user_confirmed=False)
    assert rejected and touched == set() and applied == []
    assert reqs[0].measure.value == 80                       # 脏值不得写入 float 字段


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


# ---------- B1 审查修复回归：confirm 来源门、阻塞门控、缺口字段口径 ----------

def test_b1_auto_confirm_never_promotes_to_confirmed():
    """--auto 的推荐答案来源为 assumed_auto：模型 confirm 提议不得提升条款（§6.2）。"""
    from src.code.plan_loop_agent.pipeline import auto_answers

    question = "达标口径的统计分母是什么？"
    outputs = [
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "x", "范围": "y", "验收": "z"}}],
         "is_plan_completed": False,
         "ask_user": [{"question": question,
                       "suggestion": [{"suggest_answer": "试点期间首次夜间到访者",
                                       "suggest_reason": "口径明确", "recommand": True}],
                       "requirement_id": "R1"}],
         "requirement_ops": [{"action": "add", "id": "R1",
                              "text": "至少 80% 的首次夜间到访者自助借书",
                              "kind": "acceptance"}]},
        {"edit_plan_draft_ops": [], "is_plan_completed": False, "ask_user": [],
         "requirement_ops": [{"action": "confirm", "id": "R1"}]},
    ]

    class Fake:
        progress = None

        def __init__(self):
            self.outputs = list(outputs)

        def request(self, **kwargs):
            return PlanRoundOutput.model_validate(self.outputs.pop(0))

    session = PlanModeSession("做方案", Fake(), template=PRODUCT_DESIGN_TEMPLATE)
    session.step(auto_answers)
    assert session.requirements[0].status == "assumed"
    session.step(auto_answers)
    assert session.requirements[0].status == "assumed"        # assumed_auto 不得提升
    assert any(s.kind == "assumed_auto" for s in session.answer_sources)
    assert session.corrections                                # confirm 被拒进 corrections


def test_b1_blocking_gated_and_reason_survives_run_rebuild():
    question = "正式结论所需的最低样本量是多少？"
    ask = {"question": question,
           "suggestion": [{"suggest_answer": "300", "suggest_reason": "r",
                           "recommand": True}],
           "requirement_id": "R1", "field": "minimum_sample_size"}
    outputs = [
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "x", "范围": "y", "验收": "z"}}],
         "is_plan_completed": False, "ask_user": [ask],
         "requirement_ops": [{"action": "add", "id": "R1",
                              "text": "正式结论的最低样本量"}]},
        {"edit_plan_draft_ops": [], "is_plan_completed": False, "ask_user": [ask]},
    ]

    class Fake:
        progress = None

        def __init__(self):
            self.outputs = list(outputs)

        def request(self, **kwargs):
            return PlanRoundOutput.model_validate(self.outputs.pop(0))

    session = PlanModeSession("做方案", Fake(), template=PRODUCT_DESIGN_TEMPLATE)
    session.run(lambda questions: {})          # 第二轮同题无答复 → 阻塞收口
    assert session.completed
    assert any("重复追问无新证据" in c for c in session.corrections)
    assert any("重复追问无新证据" in item for item in session.open_items)
    assert session.plan_state == "plan_pending"   # 阻塞会话不得误报 ready

    # 门控：无结构化条款的旧式会话保持假设收口（不阻塞、无阻塞痕迹）
    outputs2 = [
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "x", "范围": "y", "验收": "z"}}],
         "is_plan_completed": False, "ask_user": [ask]},
        {"edit_plan_draft_ops": [], "is_plan_completed": False, "ask_user": [ask]},
    ]

    class Fake2(Fake):
        def __init__(self):
            self.outputs = list(outputs2)

    session2 = PlanModeSession("做方案", Fake2(), template=PRODUCT_DESIGN_TEMPLATE,
                               max_rounds=2)
    session2.run(lambda questions: {})
    assert not any("重复追问" in c for c in session2.corrections)
    assert not any("重复追问" in item for item in session2.open_items)
    assert session2.assumptions.count(question) == 2   # 两次都按假设收口（旧行为不变）


def test_b1_backfill_clears_answer_field_gap_without_explicit_field():
    question = "试点的验收口径以哪份文件为准？"
    outputs = [
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "x", "范围": "y", "验收": "z"}}],
         "is_plan_completed": False,
         "ask_user": [{"question": question,
                       "suggestion": [{"suggest_answer": "立项书", "suggest_reason": "r",
                                       "recommand": True}],
                       "requirement_id": "R1"}],          # 无 field → 缺口记 "answer"
         "requirement_ops": [{"action": "add", "id": "R1",
                              "text": "验收口径与指定文件一致"}]},
        {"edit_plan_draft_ops": [], "is_plan_completed": False,
         "ask_user": [{"question": question,
                       "suggestion": [{"suggest_answer": "立项书", "suggest_reason": "r",
                                       "recommand": True}],
                       "requirement_id": "R1"}]},
    ]

    class Fake:
        progress = None

        def __init__(self):
            self.outputs = list(outputs)

        def request(self, **kwargs):
            return PlanRoundOutput.model_validate(self.outputs.pop(0))

    session = PlanModeSession("做方案", Fake(), template=PRODUCT_DESIGN_TEMPLATE)
    session.step(lambda questions: {})
    assert session.pending_gaps and session.pending_gaps[0].field == "answer"
    session.step(lambda questions: {question: "立项书"})
    assert session.pending_gaps == []             # 字段口径一致 → 缺口被答复清除
    assert session.requirements[0].status == "confirmed"
