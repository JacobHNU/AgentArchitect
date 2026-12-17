"""B1 批次验收：研发案例离线溯源——角色交接/失败复测/联调准入从条款追到正文。

MULTI_AGENT_WORKFLOW_TEMPLATE 六章模板；注入假 requester，零凭据离线。
"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import PlanRoundOutput
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop
from src.code.plan_loop_agent.pipeline import assemble_board_document
from src.code.plan_loop_agent.plan_mode import PlanModeSession
from src.code.plan_loop_agent.task_board import split_tasks
from src.code.plan_loop_agent.templates import MULTI_AGENT_WORKFLOW_TEMPLATE


class RdPlanFake:
    """一轮：登记三条研发条款（原文来源 → confirmed）+ 阶段，二轮完成合并。"""

    progress = None

    def __init__(self) -> None:
        self.outputs = [
            PlanRoundOutput.model_validate({
                "edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                         "content": {"目标": "x", "范围": "y", "验收": "z"}}],
                "is_plan_completed": False, "ask_user": [],
                "requirement_ops": [
                    {"action": "add", "id": "R1",
                     "text": "需求文档与功能设计文档有明确产出方、接收方和版本引用",
                     "kind": "constraint", "source_refs": ["user_text"]},
                    {"action": "add", "id": "R2",
                     "text": "失败报告触发开发修复，修复后进入同一模块复测",
                     "kind": "constraint", "source_refs": ["user_text"]},
                    {"action": "add", "id": "R3",
                     "text": "待复测状态不具备联调准入资格",
                     "kind": "constraint", "source_refs": ["user_text"]},
                ],
                "stage_ops": [{"action": "add", "id": "S1", "purpose": "定义工作流规则",
                               "requirement_ids": ["R1", "R2", "R3"]}],
            }),
            PlanRoundOutput.model_validate({
                "edit_plan_draft_ops": [{"action": "add", "target_id": "acceptance",
                                         "content": {"验收": "三条规则在正文可核对"}}],
                "is_plan_completed": True, "ask_user": [],
            }),
        ]

    def request(self, **kwargs):
        return self.outputs.pop(0)


class RdSplitFake:
    """拆解：三条规则各落一个对应章节槽位。"""

    progress = None

    def request(self, **kwargs):
        from src.code.plan_loop_agent.task_board import _SplitOutput
        return _SplitOutput.model_validate({"tasks": [
            {"title": "方案范围", "deliverable": "写清方案范围",
             "done_when": ["正文包含方案范围与框架决策"],
             "result_slot": "scope"},
            {"title": "范围与交接", "deliverable": "写清工件契约",
             "done_when": ["正文包含产出方、接收方和版本引用"],
             "result_slot": "roles_and_artifacts", "requirement_ids": ["R1"]},
            {"title": "需求确认与模块流转", "deliverable": "写清需求确认与模块开发流转",
             "done_when": ["正文包含需求确认与模块开发测试的流转规则"],
             "result_slot": "requirements_flow"},
            {"title": "模块交付", "deliverable": "写清模块交付门禁",
             "done_when": ["正文包含模块交付的门禁规则"],
             "result_slot": "module_delivery"},
            {"title": "失败与复测", "deliverable": "写清失败回退与复测规则",
             "done_when": ["正文包含失败报告触发修复后复测同一模块"],
             "result_slot": "failure_recovery", "requirement_ids": ["R2"]},
            {"title": "联调准入", "deliverable": "写清联调准入规则",
             "done_when": ["正文包含待复测状态不具备联调准入资格"],
             "result_slot": "integration_acceptance", "requirement_ids": ["R3"]},
        ]})


class RdLoopFake:
    """生成 + 评审：正文含复测规则；评审按条件数逐条返回 met（模板章节自带多条验收）。"""

    progress = None

    def request(self, **kwargs):
        if "findings" in (kwargs.get("spec") or {}):
            import json as _json
            payload = kwargs.get("payload", "")
            marker = "【验收条件】\n"
            indexed = {}
            if marker in payload:
                indexed = _json.loads(payload.split(marker, 1)[1].split("\n", 1)[0])
            return {"findings": [{"criterion_id": key, "met": True,
                                  "evidence_ids": ["P1"], "note": ""}
                                 for key in indexed]}
        return GenerationOutput.model_validate({
            "content": "失败报告须包含模块 ID 与构建版本并触发开发修复，"
                       "修复后进入同一模块复测；待复测状态不具备联调准入资格。"
                       + "流程细节。" * 60,
            "summary": "写清失败复测与联调准入",
            "self_check": [{"criterion": "c", "met": True, "note": "n"}],
            "need_info": "", "need_info_default": "",
        })


def test_b1_rd_case_traceability_end_to_end():
    session = PlanModeSession("多智能体研发工作流方案", RdPlanFake(),
                              template=MULTI_AGENT_WORKFLOW_TEMPLATE)
    session.step(lambda questions: {})
    assert all(r.status == "confirmed" for r in session.requirements)  # 原文来源直接确认
    session.step(lambda questions: {})
    context = session.context(MULTI_AGENT_WORKFLOW_TEMPLATE)

    board, _warnings = split_tasks(context.document, RdSplitFake(),
                                   template=MULTI_AGENT_WORKFLOW_TEMPLATE,
                                   plan=context, strict_review=False)
    by_req = {}
    for t in board.tasks:
        for rid in t.requirement_ids:
            by_req[rid] = t
    assert set(by_req) == {"R1", "R2", "R3"}
    assert by_req["R2"].result_slot == "failure_recovery"
    assert any("复测" in item for item in by_req["R2"].done_when)

    target = by_req["R2"]
    target.review_with_evidence = True
    target.minimum_done_when = ["正文包含失败报告触发修复后复测同一模块"]
    loop = TaskBoardLoop(board, RdLoopFake(), plan_document=context.document)
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    reviews = {r.task_id: r for r in board.requirement_reviews}
    assert target.id in reviews and reviews[target.id].verdict == "pass"

    document = assemble_board_document(board, summaries=loop.summaries,
                                       title="研发协作方案")
    assert "复测" in document and "联调准入" in document
