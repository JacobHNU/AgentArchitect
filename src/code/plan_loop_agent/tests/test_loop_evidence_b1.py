"""B1：loop 裁决附逐项证据、payload 条款过滤、persist 回调与落盘失败容忍。"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    PlanContext,
    Requirement,
    Task,
    TaskBoard,
)
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop, verify
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


class ReviewFake:
    progress = None

    def request(self, **kwargs):
        return {"findings": [{"criterion_id": "C1", "met": True,
                              "evidence_ids": ["P1"], "note": ""}]}


def test_b1_verify_attaches_findings_with_review_fake():
    task = Task(id="T1", title="t", deliverable="d", done_when=["正文包含回滚预案"],
                result_slot="s", review_with_evidence=True,
                minimum_done_when=["正文包含回滚预案"])
    output = GenerationOutput(content="正文包含回滚预案一节" + "补" * 130,
                              self_check=[{"criterion": "c", "met": True, "note": "n"}])
    verdict = verify(task, output, requester=ReviewFake(), context="ctx",
                     section_title="验收",
                     requirement_clauses="- [R4]（acceptance/confirmed）80% 通过")
    assert verdict.kind == "pass"
    assert verdict.findings and verdict.findings[0].criterion_id == "C1"
    assert verdict.content_fingerprint


def test_b1_verify_without_clauses_keeps_findings_empty():
    class SelfCheckOnly:
        progress = None

        def request(self, **kwargs):
            raise AssertionError("非证据任务不应发起评审请求")

    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
    output = GenerationOutput(content="字" * 150,
                              self_check=[{"criterion": "c", "met": True, "note": "n"}])
    verdict = verify(task, output, requester=SelfCheckOnly(), context="")
    assert verdict.kind == "pass" and verdict.findings == []


def test_b1_payload_uses_requirement_clauses_when_available():
    class NoopRequester:
        progress = None

        def request(self, **kwargs):
            raise AssertionError("不应发请求")

    plan = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u",
                       document="# 计划", requirements=[
                           Requirement(id="R1", text="覆盖原文范围", status="confirmed")])
    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="goal",
                requirement_ids=["R1"])
    board = TaskBoard(tasks=[task], plan=plan)
    loop = TaskBoardLoop(board, NoopRequester(), plan_document="# 计划全文")
    payload = loop._payload(task)
    assert "【本任务相关需求条款】" in payload and "R1" in payload
    assert "【计划书】" not in payload          # 条款模式下不再传整份计划书

    other = Task(id="T2", title="t2", deliverable="d", done_when=["c"], result_slot="risks")
    payload_other = loop._payload(other)
    assert "【计划书】" in payload_other         # 无关联条款的任务仍传整份计划书


def test_b1_persist_callback_called_and_failure_tolerated():
    class SeqRequester:
        progress = None

        def request(self, **kwargs):
            return GenerationOutput.model_validate({
                "content": "内容" * 80, "summary": "概要",
                "self_check": [{"criterion": "c", "met": True, "note": "n"}],
                "need_info": "", "need_info_default": ""})

    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
    board = TaskBoard(tasks=[task])
    calls: list[str] = []

    def persist(b):
        calls.append("persist")
        raise OSError("disk full")            # 落盘失败

    loop = TaskBoardLoop(board, SeqRequester(), persist=persist)
    report = loop.run()
    assert task.status == "done"
    assert calls == ["persist"]               # 被调用且异常未上抛、不重复刷
    assert report.finished_reason == "slots_filled"
    assert any("快照落盘失败" in w for w in loop.warnings)


class EvidenceSeq:
    """证据评审序列：评审调用返回 met findings，生成调用返回合格正文。"""

    progress = None

    def request(self, **kwargs):
        if "findings" in (kwargs.get("spec") or {}):
            return {"findings": [{"criterion_id": "C1", "met": True,
                                  "evidence_ids": ["P1"], "note": ""}]}
        return GenerationOutput.model_validate({
            "content": "正文包含回滚预案，" + "细节" * 70, "summary": "概要",
            "self_check": [{"criterion": "c", "met": True, "note": "n"}],
            "need_info": "", "need_info_default": ""})


def test_b1_pass_appends_requirement_review_when_findings():
    task = Task(id="T1", title="t", deliverable="d", done_when=["正文包含回滚预案"],
                result_slot="s", review_with_evidence=True,
                minimum_done_when=["正文包含回滚预案"],
                requirement_ids=["R4"])
    plan = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u", document="# c",
                       requirements=[Requirement(id="R4", text="80% 通过",
                                                 status="confirmed")])
    board = TaskBoard(tasks=[task], plan=plan)
    loop = TaskBoardLoop(board, EvidenceSeq())
    loop.run()
    assert board.requirement_reviews and board.requirement_reviews[0].task_id == "T1"
    assert board.requirement_reviews[0].verdict == "pass"
    assert board.requirement_reviews[0].findings[0].criterion_id == "C1"


def test_b1_requirement_reviews_stay_empty_without_clause_link():
    """B1 审查修复：通用 done_when 准则不得进 requirement_reviews（§6.1 默认恒空）。"""
    task = Task(id="T1", title="t", deliverable="d", done_when=["正文包含回滚预案"],
                result_slot="s", review_with_evidence=True,
                minimum_done_when=["正文包含回滚预案"])
    board = TaskBoard(tasks=[task])            # 无 plan / 无 requirement_ids
    loop = TaskBoardLoop(board, EvidenceSeq())
    loop.run()
    assert task.status == "done"
    assert board.requirement_reviews == []     # 恒空——条款溯源字段不被通用准则污染
