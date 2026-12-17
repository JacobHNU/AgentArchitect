"""P1 增量测试（D4/D5）：契约、should_plan、缺口排序、框架落盘、确认门。

零凭据、伪 requester/provider 离线；不改基线三个测试文件。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from src.code.plan_loop_agent.contracts import (
    INFO_DIMENSIONS,
    AskUserItem,
    Gap,
    InfoFrame,
    LoopConfig,
    ReActProposal,
    Suggestion,
    Task,
)
from src.code.plan_loop_agent.plan_mode import (
    PlanModeSession,
    PlanRoundOutput,
    direct_generate,
    load_frame,
    rank_gaps,
    save_frame,
    should_plan,
    should_plan_reasons,
)


class PlanFake:
    """按序吐出 PlanRoundOutput，并记录 payload。"""

    def __init__(self, outputs: list[dict]) -> None:
        self.outputs = list(outputs)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs) -> PlanRoundOutput:
        self.payloads.append(kwargs["payload"])
        return PlanRoundOutput.model_validate(self.outputs.pop(0))


def plan_done(topic: str = "目标") -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {topic: "可交付"}},
        ],
        "is_plan_completed": True,
        "ask_user": [],
    }


# ---------- D4：契约基础 ----------

def test_d4_new_contracts_validate_and_defaults():
    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
    assert task.execution_mode == "direct"
    assert task.max_steps == 6 and task.budget_s == 120.0
    assert task.required is True
    assert task.minimum_done_when == [] and task.target_done_when == []
    assert LoopConfig().max_replan == 1

    gap = Gap(dimension="acceptance", question="验收？", impact=3.0, uncertainty=0.8, score=999)
    assert gap.score == pytest.approx(2.4)          # 模型自报 score 不被采信

    frame = InfoFrame.from_text("写一篇方案")
    assert set(frame.fields) == set(INFO_DIMENSIONS)

    with pytest.raises(ValidationError):
        ReActProposal(thought="x", action="delete_all", args={})
    with pytest.raises(ValidationError):
        Gap(dimension="bad_dim", question="x", impact=1, uncertainty=1)

    item = AskUserItem(question="q", suggestion=[Suggestion(
        suggest_answer="a", suggest_reason="r", recommand=True)], why="优先级冲突")
    assert item.why == "优先级冲突"


# ---------- D5/N12：should_plan 两分支 ----------

SUFFICIENT = (
    "写一份 300-500 字复盘会方案，目标明确，包含背景与用户，技术栈不限，"
    "交付物为文档，验收标准：至少 3 条行动项，不依赖外部系统。"
)


def test_d5_should_plan_sufficient_goes_direct_and_insufficient_goes_plan():
    frame = InfoFrame.from_text(SUFFICIENT)
    need, reasons = should_plan_reasons(SUFFICIENT, frame)
    assert need is False, reasons
    assert should_plan(SUFFICIENT, frame) is False
    direct = direct_generate(SUFFICIENT, title="复盘会")
    assert "直接生成" in direct.document and direct.quality == "full"

    text = "做一个方案，可以看情况选 A/B，依赖第三方系统，验收以后再说。"
    need, reasons = should_plan_reasons(text, InfoFrame.from_text(text))
    assert need is True
    assert len(reasons) >= 3                       # 五条判定中多条命中


# ---------- D5/N13：缺口排序 ----------

def test_d5_rank_gaps_by_score_and_keep_top_three():
    frame = InfoFrame.from_text("写个方案")
    frame.fields["acceptance"].why = "验收口径未定"
    frame.fields["constraints"].why = "优先级冲突：时间与预算互相挤压"
    gaps = rank_gaps(frame)
    assert len(gaps) == 3
    assert [g.score for g in gaps] == sorted([g.score for g in gaps], reverse=True)
    assert gaps[0].dimension == "acceptance"       # 影响 3 × 不确定 1
    assert all(0.0 <= g.score <= 3.0 for g in gaps)
    must = [g for g in gaps if g.must_ask]
    assert any("优先级冲突" in g.why for g in must)


# ---------- D5/N14：框架落盘与恢复 ----------

def test_d5_frame_save_load_and_reinjection(tmp_path: Path):
    frame = InfoFrame.from_text("规划复盘会，验收标准要明确")
    frame.record_answer("验收标准是什么？", "至少 3 条行动项")
    frame.record_assumption("风险如何评估？")
    path = save_frame("s1", frame, base_dir=tmp_path)
    restored = load_frame("s1", base_dir=tmp_path)
    assert path.exists() and restored is not None
    assert restored.fields["acceptance"].status == "known"
    assert restored.fields["risks"].status == "assumption"

    fake = PlanFake([{
        "edit_plan_draft_ops": [], "is_plan_completed": False,
        "ask_user": [{"question": "范围包含哪些？", "suggestion": [
            {"suggest_answer": "核心场景", "suggest_reason": "先收敛", "recommand": True}]}],
    }, plan_done()])
    session = PlanModeSession("规划复盘会", fake, max_rounds=2, frame=restored)
    session.run(lambda questions: {"范围包含哪些？": "核心场景"})
    second = fake.payloads[1]
    assert "至少 3 条行动项" in second and "已澄清" in second
    assert "风险" in second and "已按假设收口" in second


# ---------- D5/N17：确认门三态（Plan 层） ----------

def test_d5_confirm_gate_confirm_modify_stop():
    # confirm：一次完成
    session = PlanModeSession("p", PlanFake([plan_done()]), max_rounds=2)
    session.run(lambda _: {}, confirm_provider=lambda doc: "确认")
    assert session.confirmation == "confirm" and session.completed

    # modify：回 Plan 再补一轮，第二次确认才终局
    revision = plan_done("验收")
    revision["edit_plan_draft_ops"][0]["action"] = "edit"
    fake = PlanFake([plan_done("范围"), revision])
    seen: list[str] = []
    session = PlanModeSession("p", fake, max_rounds=3)
    session.run(lambda _: {}, confirm_provider=lambda doc: (
        seen.append(doc) or ("修改：补验收" if len(seen) == 1 else "确认")
    ))
    assert session.confirmation == "confirm"
    assert len(seen) == 2 and "## 范围" in seen[0]

    # stop："先按这个做"叫停，不进入拆任务
    session = PlanModeSession("p", PlanFake([plan_done()]), max_rounds=2)
    session.run(lambda _: {}, confirm_provider=lambda doc: "先按这个做")
    assert session.confirmation == "stop" and session.completed


# ---------- B1（第一批）：需求条款、阶段、缺口与结构化裁决 ----------

def test_b1_requirement_and_stage_defaults_and_roundtrip():
    from src.code.plan_loop_agent.contracts import (
        PendingGap,
        PlanStage,
        Requirement,
        RequirementMeasure,
    )
    r = Requirement(id="R4", text="至少 80% 的首次夜间到访者无需人工协助完成自助借书",
                    kind="acceptance", status="confirmed", severity="required",
                    source_refs=["clarification:Q2"],
                    measure=RequirementMeasure(operator=">=", value=80, unit="%"))
    assert r.measure.value == 80 and r.measure.numerator == ""
    s = PlanStage(id="S1", purpose="定义范围与交接", requirement_ids=["R4"])
    g = PendingGap(requirement_id="R5", field="minimum_sample_size",
                   blocks="pilot_conclusion")
    # JSON 往返
    r2 = Requirement.model_validate_json(r.model_dump_json())
    assert r2 == r and r2.measure.unit == "%"
    assert PlanStage.model_validate_json(s.model_dump_json()) == s
    assert PendingGap.model_validate_json(g.model_dump_json()) == g


def test_b1_plan_context_new_fields_default_and_roundtrip():
    from src.code.plan_loop_agent.contracts import PlanContext
    from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE
    ctx = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u")
    assert ctx.schema_version == 1 and ctx.revision == 1
    assert ctx.requirements == [] and ctx.stages == []
    assert ctx.pending_gaps == [] and ctx.answer_sources == []
    assert ctx.document_edited is False and ctx.plan_state == ""
    restored = PlanContext.model_validate_json(ctx.model_dump_json())
    assert restored.revision == 1 and restored.plan_state == ""
    assert restored.template == PRODUCT_DESIGN_TEMPLATE


def test_b1_task_board_new_fields_default():
    from src.code.plan_loop_agent.contracts import TaskBoard
    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
    assert task.stage_id == "" and task.requirement_ids == []
    assert task.acceptance_items == [] and task.input_refs == []
    board = TaskBoard(tasks=[task])
    assert board.schema_version == 1 and board.plan_revision == 0
    assert board.requirement_reviews == [] and board.consumed_fingerprints == {}
    legacy = TaskBoard.model_validate_json(TaskBoard(tasks=[task]).model_dump_json())
    assert legacy.schema_version == 1


def test_b1_review_verdict_findings_default():
    from src.code.plan_loop_agent.contracts import ReviewVerdict
    v = ReviewVerdict(kind="pass")
    assert v.findings == [] and v.content_fingerprint == ""


# ---------- B1/Plan：字段级澄清定位、requirement ops 契约与三态 ----------

def test_b1_ask_user_item_optional_requirement_fields():
    item = AskUserItem(question="达标结论需要的最低样本量是多少？",
                       suggestion=[Suggestion(suggest_answer="300",
                                              suggest_reason="常见口径", recommand=True)],
                       requirement_id="R5", field="minimum_sample_size")
    assert item.requirement_id == "R5" and item.field == "minimum_sample_size"
    old = AskUserItem(question="q", suggestion=[Suggestion(suggest_answer="a",
                                                           suggest_reason="r")])
    assert old.requirement_id == "" and old.field == ""


def test_b1_plan_round_output_tolerates_new_ops_keys():
    from src.code.plan_loop_agent.contracts import PlanRoundOutput
    out = PlanRoundOutput.model_validate({
        "edit_plan_draft_ops": [], "is_plan_completed": True, "ask_user": [],
        "requirement_ops": [{"action": "add", "text": "至少 80% 通过"}],
    })
    assert out.requirement_ops[0].action == "add" and out.stage_ops == []
    old = PlanRoundOutput.model_validate({"edit_plan_draft_ops": [],
                                          "is_plan_completed": True,
                                          "ask_user": []})   # 旧 fixture 形态（ask_user 恒传）
    assert old.requirement_ops == [] and old.stage_ops == []


def test_b1_session_registry_fields_and_plan_state():
    from src.code.plan_loop_agent.contracts import Requirement
    from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE

    class DoneFake:
        progress = None

        def request(self, **kwargs):
            return PlanRoundOutput.model_validate({
                "edit_plan_draft_ops": [], "is_plan_completed": True,
                "ask_user": [],
            })

    session = PlanModeSession("做方案", DoneFake(), template=PRODUCT_DESIGN_TEMPLATE)
    assert session.requirements == [] and session.revision == 1
    assert session.plan_state == "plan_ready"   # 派生口径与 pipeline context.ready 完全一致
    session.requirements.append(Requirement(id="R1", text="覆盖原文范围",
                                            status="assumed"))
    ctx = session.context(PRODUCT_DESIGN_TEMPLATE)
    assert ctx.requirements[0].id == "R1" and ctx.revision == 1
    assert ctx.schema_version == 1
    # B1（§6.2）：悬空条款（无责任阶段、草稿未覆盖）→ 序列化前检查使其不可拆解
    assert ctx.ready is False and ctx.plan_state == "plan_pending"
    assert any("需求 R1 缺少责任阶段" in item for item in ctx.open_items)

    # modify 回环到轮数上限 → plan_pending
    session2 = PlanModeSession("做方案", DoneFake(), template=PRODUCT_DESIGN_TEMPLATE,
                               max_rounds=2)
    session2.run(lambda questions: {},
                 confirm_provider=lambda doc: "修改：补充")
    assert session2.plan_state == "plan_pending"

    # 用户叫停 → plan_stopped
    session3 = PlanModeSession("做方案", DoneFake(), template=PRODUCT_DESIGN_TEMPLATE)
    session3.run(lambda questions: {},
                 confirm_provider=lambda doc: "先按这个做")
    assert session3.plan_state == "plan_stopped"
