import json
from types import SimpleNamespace

from src.code.plan_loop_agent import DocumentTemplate, PlanContext, SectionSpec, TaskBoard, run_plan_loop
from src.code.plan_loop_agent import demo
from src.code.plan_loop_agent.contracts import InfoFrame, PlanDraft, PlanEditOp
from src.code.plan_loop_agent.pipeline import assemble_board_document
from src.code.plan_loop_agent.plan_mode import plan_round_budget
from src.code.plan_loop_agent.requester import JsonRequester, RequestError
from src.code.plan_loop_agent.review import review_conditions
from src.code.plan_loop_agent.templates import MULTI_AGENT_WORKFLOW_TEMPLATE, propose_template


CUSTOM = DocumentTemplate(
    id="workflow", name="研发协作方案",
    sections=(
        SectionSpec(key="gates", title="测试门禁", min_chars=10,
                    minimum_done_when=("说明失败回退条件",)),
        SectionSpec(key="handoff", title="交接", min_chars=10),
        SectionSpec(key="appendix", title="可选附录", required=False),
    ),
)
BODY = "测试失败时以模块测试报告退回开发 Agent，修复后回同一模块复测。"
QUESTION = "测试失败后的验收如何处理？"


def plan_response(content, *, action="add", ready=True, questions=None):
    return {
        "edit_plan_draft_ops": [{"action": action, "target_id": "root", "content": content}],
        "is_plan_completed": ready, "ask_user": questions or [],
    }


def ready_plan():
    return plan_response({
        "目标": "说明研发交接和测试门禁",
        "范围": "编写评审方案",
        "验收": "方案写清门禁与报告",
    })


class Scenario:
    def __init__(self, sections=("handoff", "gates"), plan_rounds=None):
        self.sections = sections
        self.plan_rounds = iter(plan_rounds if plan_rounds is not None else [ready_plan()])
        self.calls = []
        self.integration_passes = True
        self.requester = JsonRequester(self.respond)

    def respond(self, payload, instruct):
        self.calls.append(payload)
        if payload.startswith("user_input"):
            response = next(self.plan_rounds)
            if isinstance(response, Exception):
                raise response
            return response
        if payload.startswith("用户需求："):
            return {"recommendation": "custom", "reason": "按工作流交接组织", "name": CUSTOM.name,
                    "sections": [item.model_dump() for item in CUSTOM.sections]}
        if payload.startswith("【计划书】"):
            return {"tasks": [
                {"title": key, "result_slot": key, "deliverable": "写出相应工件",
                 "done_when": ["说明报告责任"],
                 "decision_ids": ["D1"] if key == "gates" and "【已确认决定与 ID】" in payload else []}
                for key in self.sections
            ]}
        if payload.startswith("【验收条件】"):
            criteria = json.loads(payload.splitlines()[1])
            is_integration = "## 测试门禁" in payload and "## 交接" in payload
            required_evidence = "## 验收" if payload.find("【稿件】\nP1 # 计划：") >= 0 else BODY
            if "交付：写出相应工件" in payload:
                required_evidence = "说明报告责任"
            evidence_id = next(line.split(" ", 1)[0] for line in payload.splitlines()
                               if line.startswith("P") and required_evidence in line)
            return {"findings": [
                {"criterion_id": key, "met": self.integration_passes or not is_integration,
                 "evidence_ids": [evidence_id], "note": "联调准入与模块状态不一致"}
                for key in criteria
            ]}
        return {"content": BODY, "summary": "测试报告及复测",
                "self_check": [{"criterion": "无关项", "met": True}], "need_info": ""}


def test_selected_template_carries_clarification_and_survives_stage_resume(tmp_path, monkeypatch):
    scenario = Scenario(plan_rounds=[
        plan_response({"目标": "形成研发协作方案"}, ready=False, questions=[{
            "question": QUESTION,
            "suggestion": [{"suggest_answer": "复测同一模块", "suggest_reason": "保留上下文", "recommand": True}],
        }]),
        plan_response({"范围": "只写方案", "验收": "失败后复测同一模块"}, action="edit"),
    ])
    result = run_plan_loop("请写研发工作流", template=CUSTOM, requester=scenario.requester)

    assert result.extra["quality"] == "full"
    assert result.document.index("## 测试门禁") < result.document.index("## 交接")
    assert "可选附录" not in result.document
    assert "商业价值" not in result.document
    assert all("复测同一模块" in payload for payload in scenario.calls
               if payload.startswith(("【计划书】", "【任务】", "【验收条件】")))
    restored = TaskBoard.model_validate_json(result.board.model_dump_json())
    assert restored.template == CUSTOM and restored.plan.clarified[QUESTION] == "复测同一模块"
    assert restored.task("T2").decision_ids == ["D1"]
    assert assemble_board_document(restored, summaries=restored.summaries, title=CUSTOM.name) == result.document

    monkeypatch.setattr(demo, "OUT_DIR", tmp_path)
    args = SimpleNamespace(mode="direct", allow_partial=False)
    call_count = len(scenario.calls)
    assert demo._run_loop_stage(restored, demo.auto_answers, args, requester=scenario.requester) == 0
    assert len(scenario.calls) == call_count
    assert "## 测试门禁" in next(tmp_path.glob("*_交付文档.md")).read_text(encoding="utf-8")


def test_auto_waits_for_confirmation_and_uses_the_edited_section_count():
    pending = Scenario()
    result = run_plan_loop("请写研发工作流", document_type="auto", requester=pending.requester)
    assert result.report.finished_reason == "template_pending"
    assert len(pending.calls) == 1
    candidate = DocumentTemplate.model_validate(result.extra["template_candidate"])
    assert len(candidate.sections) == 3

    accepted = Scenario(sections=("gates",))

    def confirm(proposed, reason):
        assert reason
        return DocumentTemplate(id="one_section", name="测试方案", sections=(proposed.sections[0],))

    result = run_plan_loop("请写研发工作流", document_type="auto",
                           template_confirm=confirm, requester=accepted.requester)
    assert result.board.template.keys == ("gates",)
    assert result.extra["quality"] == "full"
    assert "## 测试门禁" in result.document and "## 交接" not in result.document


def test_plan_cli_recommends_template_and_accepts_inline_sections(tmp_path, monkeypatch, capsys):
    scenario = Scenario()
    monkeypatch.setattr(demo, "LLM_AVAILABLE", True)
    monkeypatch.setattr(demo, "OUT_DIR", tmp_path)
    monkeypatch.setattr(demo, "run_plan_loop",
                        lambda user_text, **options: run_plan_loop(user_text, requester=scenario.requester, **options))
    monkeypatch.setattr("builtins.input", lambda _: "handoff=角色分工,gates=模块测试,architecture=技术设计")

    assert demo.main(["--stage", "plan", "--ask", "规划多智能体研发工作流", "--plan-rounds", "7"]) == 0
    context = PlanContext.model_validate_json(next(tmp_path.glob("*_计划书.json")).read_bytes())
    assert context.ready
    assert context.template.keys == ("handoff", "gates", "architecture")
    assert context.template.titles["architecture"] == "技术设计"
    assert context.template.sections[1].minimum_done_when == CUSTOM.sections[0].minimum_done_when
    printed = capsys.readouterr().out
    assert "可照抄本场景的示例" in printed
    assert "Plan 请求上限 7 轮" in printed
    assert scenario.calls[0].startswith("用户需求：")


def test_model_template_accepts_a_single_criterion_returned_as_text():
    requester = JsonRequester(lambda *_: {
        "recommendation": "custom", "reason": "需要工作流文档", "name": "协作方案",
        "sections": [{"key": "gates", "title": "测试门禁", "minimum_done_when": "写清失败回退"}],
        "integration_checks": "",
    })
    template, _ = propose_template("写协作方案", requester)
    assert template.sections[0].minimum_done_when == ("写清失败回退",)
    assert len(requester.calls) == 1


def test_explicit_outline_and_length_survive_template_selection_and_assembly():
    user_text = "写一页《活动须知》，300–450 字，恰好三节，依次为「入场」「物品寄存」「离场」。"
    requester = JsonRequester(lambda *_: None)
    template, _ = propose_template(user_text, requester)
    assert not requester.calls
    assert tuple(template.titles.values()) == ("入场", "物品寄存", "离场")
    assert all(section.min_chars < section.max_chars < 150 for section in template.sections)
    board = TaskBoard(
        template=template,
        tasks=[{"id": "T1", "title": "入场", "deliverable": "正文", "done_when": ["写明时间"],
                "result_slot": "section_1"}],
        slots={key: "正文内容" for key in template.keys},
    )
    document = assemble_board_document(board, title=template.name)
    assert document == "# 活动须知\n\n## 入场\n\n正文内容\n\n## 物品寄存\n\n正文内容\n\n## 离场\n\n正文内容\n"


def test_plan_program_assigns_missing_id_for_add_without_guessing_edit_target():
    draft = PlanDraft()
    ops = [PlanEditOp(action="add", content={"目标": "说明流程"}),
           PlanEditOp(action="add", target_id="", content={"验收": "核对输出"})]
    assert draft.apply_ops(ops) == []
    assert len(draft.entries) == 2
    assert all(key for key in draft.entries)


def test_template_service_failure_allows_manual_template_in_same_plan():
    scenario = Scenario()

    def respond(payload, instruction):
        if payload.startswith("用户需求："):
            raise RequestError("Service unavailable")
        return scenario.respond(payload, instruction)

    explanations = []
    result = run_plan_loop("写一份工作流", document_type="auto", plan_only=True,
                           requester=JsonRequester(respond),
                           template_fallback=lambda reason: (explanations.append(reason) or CUSTOM))
    assert explanations
    assert result.report.finished_reason == "plan_ready"
    assert result.plan_context.template == CUSTOM


def test_review_checks_absence_without_requiring_an_impossible_quote():
    requester = JsonRequester(lambda *_: {"findings": [
        {"criterion_id": "C1", "met": True, "absence_checked": True,
         "note": "逐段检查，未出现电话号码"},
        {"criterion_id": "C2", "met": True, "absence_checked": True,
         "note": "逐段检查，未出现电话号码"},
    ]})
    gaps = review_conditions(requester, "请通过馆方微信公众号私信咨询。", [
        "正文不发布电话号码",
        "正文不发布电话号码且写明柜台地址",
    ])
    assert len(gaps) == 1
    assert "柜台地址" in gaps[0]


def test_default_budget_grows_with_open_decisions_and_connected_sections():
    frame = InfoFrame.from_text("规划一场会议")
    known = frame.model_copy(deep=True)
    for dimension in known.fields:
        known.mark(dimension, "known", "用户已明确")

    assert plan_round_budget(known, CUSTOM) == 2
    assert plan_round_budget(frame, CUSTOM) > plan_round_budget(known, CUSTOM)
    assert plan_round_budget(frame, MULTI_AGENT_WORKFLOW_TEMPLATE) > plan_round_budget(frame, CUSTOM)


def test_answer_at_the_round_limit_is_visible_and_requires_consolidation():
    initial = ready_plan()
    initial["is_plan_completed"] = False
    initial["ask_user"] = [{
        "question": "风险清单是否补入交付物冲突？",
        "suggestion": [{"suggest_answer": "补入 Agent 理解差异导致文档冲突",
                        "suggest_reason": "保留跨角色风险", "recommand": True}],
    }]
    scenario = Scenario(plan_rounds=[initial])
    pending = run_plan_loop("写研发工作流", template=CUSTOM, plan_rounds=1, requester=scenario.requester)

    assert pending.report.finished_reason == "plan_pending"
    assert pending.plan_context.answers_pending and not pending.plan_context.ready
    assert "补入 Agent 理解差异导致文档冲突" in pending.plan_document
    assert len(scenario.calls) == 1
    context = PlanContext.model_validate_json(pending.plan_context.model_dump_json())
    resumed = Scenario(plan_rounds=[plan_response(
        {"风险": "Agent 理解差异可能导致文档冲突，采用文档版本核对"}, action="edit",
    )])
    result = run_plan_loop("写研发工作流", resume_plan=context, plan_only=True, requester=resumed.requester)
    assert result.report.finished_reason == "plan_ready"
    assert not result.plan_context.answers_pending
    assert "补入 Agent 理解差异导致文档冲突" in resumed.calls[0]
    assert "采用文档版本核对" in result.plan_document


def test_template_dependencies_control_execution_independently_of_heading_order():
    ordered = DocumentTemplate(
        id="ordered", name="交付方案",
        sections=(
            SectionSpec(key="gates", title="测试门禁", min_chars=10, depends_on=("handoff",)),
            SectionSpec(key="handoff", title="交接", min_chars=10),
        ),
    )
    scenario = Scenario(sections=("gates", "handoff"))
    result = run_plan_loop("写研发工作流", template=ordered, requester=scenario.requester)
    assert result.board.task("T1").depends_on == ["T2"]
    assert [log.task_id for log in result.report.logs if log.verdict == "pass"] == ["T2", "T1"]
    assert result.document.index("## 测试门禁") < result.document.index("## 交接")


def test_rejected_plan_edits_keep_recoverable_state_and_prevent_split():
    conflict = plan_response({"范围": "只写方案", "验收": "说明模块复测"})
    scenario = Scenario(plan_rounds=[plan_response({"目标": "形成协作方案"}, ready=False), conflict])
    result = run_plan_loop("请写研发工作流", template=CUSTOM,
                           requester=scenario.requester, plan_rounds=2)
    assert result.report.finished_reason == "plan_pending"
    assert len(scenario.calls) == 2
    assert any("root" in item for item in result.plan_context.open_items)
    assert result.plan_context.draft.entries == {"root": {"目标": "形成协作方案"}}

    resumed = Scenario(plan_rounds=[plan_response({"范围": "只写方案", "验收": "明确门禁"}, action="edit")])
    context = PlanContext.model_validate_json(result.plan_context.model_dump_json())
    complete = run_plan_loop("请写研发工作流", resume_plan=context, requester=resumed.requester)
    assert complete.extra["quality"] == "full"
    assert "请修正上轮被拒" in resumed.calls[0]


def test_plan_rechecks_that_the_user_decision_reaches_the_body_before_split():
    class ClarificationScenario(Scenario):
        def respond(self, payload, instruct):
            if payload.startswith("【验收条件】"):
                self.calls.append(payload)
                assert "复测同一模块" in payload
                _, _, manuscript = payload.partition("【稿件】")
                evidence = next(
                    (line.split(" ", 1)[0] for line in manuscript.splitlines()
                     if line.startswith("P") and "复测同一模块" in line),
                    "",
                )
                return {"findings": [{
                    "criterion_id": "C1", "met": bool(evidence),
                    "evidence_ids": [evidence] if evidence else [],
                    "note": "验收条款缺少同模块复测",
                }]}
            return super().respond(payload, instruct)

    scenario = ClarificationScenario(plan_rounds=[
        plan_response({"目标": "形成研发协作方案"}, ready=False, questions=[{
            "question": QUESTION,
            "suggestion": [{"suggest_answer": "复测同一模块", "suggest_reason": "保留上下文", "recommand": True}],
        }]),
        plan_response({"范围": "只写方案", "验收": "核对角色分工"}, action="edit"),
        plan_response({"验收": "修复后复测同一模块，再进入联调"}, action="edit"),
    ])
    result = run_plan_loop("写研发工作流", template=CUSTOM, plan_only=True, requester=scenario.requester)
    assert result.report.finished_reason == "plan_ready"
    assert "验收条款缺少同模块复测" in scenario.calls[3]
    body = result.plan_document.partition("## 澄清、假设与待确认")[0]
    assert "修复后复测同一模块" in body


def test_split_rejects_unverified_attribution_and_keeps_the_confirmed_threshold():
    from src.code.plan_loop_agent.task_board import split_tasks

    template = DocumentTemplate(
        id="pilot", name="试点",
        sections=(SectionSpec(key="acceptance", title="试点验收"),),
    )
    plan = PlanContext(template=template, user_text="设计借阅试点", strict_review=True,
                       clarified={"如何验收": "至少 80% 无需人工协助",
                                  "重复确认": "至少 80% 无需人工协助"})
    reviews = []

    def respond(payload, instruct):
        if payload.startswith("【验收条件】"):
            reviews.append(payload)
            assert "落实已确认决定 D1" not in payload
            invented = "仅归因于线下流程" in payload
            return {"findings": [
                {"criterion_id": "C1", "met": True, "evidence_ids": ["P3"]},
                {"criterion_id": "C2", "met": not invented, "absence_checked": not invented,
                 "note": "归因未经确认" if invented else "未发现未经确认的推断"},
            ]}
        if reviews:
            assert "归因未经确认" in payload
        return {"tasks": [{
            "title": "撰写试点验收", "result_slot": "acceptance",
            "deliverable": "编写试点验收标准及统计方法",
            "decision_ids": ["D1"],
            "done_when": [
                "正文写明试点验收门槛为至少 80% 无需人工协助",
                *([] if reviews else ["正文写明指标未达标仅归因于线下流程"]),
            ],
        }]}

    board, _ = split_tasks("试点计划", JsonRequester(respond), plan=plan)
    assert list(plan.decisions) == ["D1", "D2"]
    assert len(reviews) == 2
    assert board.tasks[0].done_when == ["正文写明试点验收门槛为至少 80% 无需人工协助"]


def test_cross_section_failure_keeps_strict_output_pending():
    contract = CUSTOM.model_copy(update={"integration_checks": ("模块状态与联调准入一致",)})
    scenario = Scenario()
    scenario.integration_passes = False
    result = run_plan_loop("请写研发工作流", template=contract, requester=scenario.requester)
    assert result.report.finished_reason == "slots_filled"
    assert result.extra["quality"] == "partial"
    assert "联调准入与模块状态不一致" in result.extra["gaps"][0]
    assert result.document == ""


def test_request_failure_retains_plan_without_dispatching_split():
    scenario = Scenario(plan_rounds=[
        plan_response({"目标": "形成协作方案"}, ready=False),
        RequestError("invalid API key"),
    ])
    result = run_plan_loop("请写研发工作流", template=CUSTOM, requester=scenario.requester)
    assert result.report.finished_reason == "plan_request_failed"
    assert list(result.plan_context.draft.entries) == ["root"]
    assert len(scenario.calls) == 2


def test_transient_plan_request_retries_within_the_same_round():
    scenario = Scenario(plan_rounds=[RequestError("ReadTimeout"), ready_plan()])
    result = run_plan_loop("请写研发工作流", template=CUSTOM,
                           requester=scenario.requester, plan_rounds=1)
    assert result.extra["quality"] == "full"
    assert scenario.calls[0] == scenario.calls[1]


def test_combined_plan_heading_counts_as_both_goal_and_scope():
    scenario = Scenario(plan_rounds=[
        plan_response({"目标与范围": "编写一份研发工作流方案", "验收": "写清测试报告"}),
    ])
    result = run_plan_loop("请写研发工作流", template=CUSTOM, requester=scenario.requester)
    assert result.extra["quality"] == "full"
    assert "## 范围\n\n- 目标与范围" in result.plan_document


def test_independent_review_rejects_an_unrelated_condition_and_fabricated_quote():
    from src.code.plan_loop_agent.loop import GenerationOutput, verify
    from src.code.plan_loop_agent.contracts import Task

    task = Task(id="T1", title="模块测试", deliverable="写出测试门禁", result_slot="gates",
                done_when=["给出失败回退条件"], min_chars=4, review_with_evidence=True)
    output = GenerationOutput(content=BODY, self_check=[{"criterion": "无关项", "met": True}])
    requester = JsonRequester(lambda *_: {"findings": [
        {"criterion_id": "C2", "met": True, "evidence": BODY},
        {"criterion_id": "C1", "met": True, "evidence": "伪造引文"},
    ]})
    verdict = verify(task, output, requester=requester)
    assert verdict.kind == "retryable"
    assert "无法在正文中定位" in verdict.feedback and "未知条件" in verdict.feedback
