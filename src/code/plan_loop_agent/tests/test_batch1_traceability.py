"""B1 批次验收：图书馆案例离线溯源——R4 条款 → 任务 → 逐准则证据 → 正文。

从来源条款（80% + 分母）一路追到最终文档，全程注入假 requester，零凭据。
"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import PlanRoundOutput
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop
from src.code.plan_loop_agent.pipeline import assemble_board_document
from src.code.plan_loop_agent.plan_mode import PlanModeSession
from src.code.plan_loop_agent.task_board import split_tasks
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE

_QUESTION = "试点达标口径的统计分母是什么？"


class PlanFake:
    """两轮：①登记 R4/R5 与阶段 + 问分母；②合并答复并完成。"""

    progress = None

    def __init__(self) -> None:
        self.outputs = [
            PlanRoundOutput.model_validate({
                "edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                         "content": {"目标": "x", "范围": "y", "验收": "z"}}],
                "is_plan_completed": False,
                "ask_user": [{"question": _QUESTION,
                              "suggestion": [{"suggest_answer": "试点期间首次夜间到访者",
                                              "suggest_reason": "口径明确", "recommand": True}],
                              "why": "分母未定不能下结论",
                              "requirement_id": "R4", "field": "measure.denominator"}],
                "requirement_ops": [
                    {"action": "add", "id": "R4",
                     "text": "至少 80% 的首次夜间到访者无需人工协助完成自助借书",
                     "kind": "acceptance", "source_refs": ["clarification:Q2"],
                     "measure": {"operator": ">=", "value": 80, "unit": "%"}},
                    {"action": "add", "id": "R5",
                     "text": "能够作出正式达标结论的最低样本量", "kind": "acceptance",
                     "status": "open"},
                ],
                "stage_ops": [{"action": "add", "id": "S1", "purpose": "试点设计与观测",
                               "requirement_ids": ["R4", "R5"]}],
            }),
            PlanRoundOutput.model_validate({
                "edit_plan_draft_ops": [{"action": "add", "target_id": "acceptance",
                                         "content": {"验收": "达标口径按已确认分母计算"}}],
                "is_plan_completed": True, "ask_user": [],
            }),
        ]

    def request(self, **kwargs):
        return self.outputs.pop(0)


class SplitFake:
    """拆解：八槽齐备；acceptance 任务负责 R4，done_when 原样保留 80% 数值。"""

    progress = None

    def request(self, **kwargs):
        from src.code.plan_loop_agent.task_board import _SplitOutput
        plain = [{"title": f"{key} 部分", "deliverable": f"写清{key}章节内容",
                  "done_when": ["正文包含该部分所需内容"], "result_slot": key}
                 for key in ("background", "users", "scenarios",
                             "features", "implementation", "interaction", "risks")]
        return _SplitOutput.model_validate({"tasks": plain + [{
            "title": "试点达标口径与观测方法", "deliverable": "写清达标口径与观测方法",
            "done_when": ["正文包含至少 80% 的首次夜间到访者通过自助借书"],
            "result_slot": "value", "requirement_ids": ["R4"],
        }]})


class LoopFake:
    """生成 + 证据评审：正文含 80%，评审逐准则通过。"""

    progress = None

    def request(self, **kwargs):
        if "findings" in (kwargs.get("spec") or {}):
            return {"findings": [{"criterion_id": "C1", "met": True,
                                  "evidence_ids": ["P1"], "note": ""}]}
        return GenerationOutput.model_validate({
            "content": "试点期间首次夜间到访者中至少 80% 无需人工协助完成自助借书，"
                       "统计分母以已澄清口径为准。" + "实施细节。" * 60,
            "summary": "写明达标口径",
            "self_check": [{"criterion": "c", "met": True, "note": "n"}],
            "need_info": "", "need_info_default": "",
        })


def test_b1_library_case_traceability_end_to_end():
    # --- Plan：澄清答案回填 R4 分母并确认（R5 留 open，不阻塞试点设计） ---
    session = PlanModeSession("图书馆自助借书试点", PlanFake(),
                              template=PRODUCT_DESIGN_TEMPLATE)
    session.step(lambda questions: {_QUESTION: "试点期间首次夜间到访者"})
    r4 = next(r for r in session.requirements if r.id == "R4")
    assert r4.status == "confirmed" and r4.measure.denominator == "试点期间首次夜间到访者"
    r5 = next(r for r in session.requirements if r.id == "R5")
    assert r5.status == "open"
    session.step(lambda questions: {})
    assert session.completed and session.plan_state == "plan_ready"

    context = session.context(PRODUCT_DESIGN_TEMPLATE)
    # --- Split：必需条款 R4 有任务负责，数值保留在 done_when ---
    board, _warnings = split_tasks(context.document, SplitFake(), template=PRODUCT_DESIGN_TEMPLATE,
                                   plan=context, strict_review=False)
    owner = next(t for t in board.tasks if "R4" in t.requirement_ids)
    assert any("80%" in item for item in owner.done_when)
    assert [a.id for a in owner.acceptance_items] == []
    # R5 是 open：不强制覆盖（条件式交付路径）
    assert all("R5" not in t.requirement_ids for t in board.tasks)

    # --- Loop：逐准则证据落板 ---
    owner.review_with_evidence = True
    owner.minimum_done_when = ["正文包含至少 80% 的首次夜间到访者通过自助借书"]
    loop = TaskBoardLoop(board, LoopFake(), plan_document=context.document)
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    assert board.requirement_reviews, "逐准则证据必须随通过提交落板"
    review = board.requirement_reviews[0]
    assert review.task_id == owner.id and review.verdict == "pass"
    assert review.findings[0].met is True and review.content_fingerprint

    # --- 交付：正文可溯源到 R4 数值口径 ---
    document = assemble_board_document(board, summaries=loop.summaries, title="试点方案")
    assert "80%" in document
