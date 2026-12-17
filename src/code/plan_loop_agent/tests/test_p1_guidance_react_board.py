"""P1 增量测试（D6/D7/D8）：软指引、内层 ReAct、任务拆分校验。"""

from __future__ import annotations

import itertools

from src.code.plan_loop_agent.contracts import Task, TaskBoard
from src.code.plan_loop_agent.guidance import (
    NO_PROGRESS_LIMIT,
    ProgressLedger,
    build_guidance,
    escalate,
    judge_progress,
    signature,
)
from src.code.plan_loop_agent.react import ReactOutcome, run_react
from src.code.plan_loop_agent.task_board import split_tasks

LONG = "覆盖要点。" + "细" * 130   # >120，submit 时可通过长度与自检


def board_with(task: Task) -> TaskBoard:
    board = TaskBoard(tasks=[task])
    board.slots[task.result_slot] = None
    return board


class ProposalFake:
    """按序吐出 ReActProposal；用尽则断言（防内层多跑）。"""

    def __init__(self, proposals) -> None:
        self.proposals = list(proposals)
        self.progress = None

    def request(self, **kwargs):
        if not self.proposals:
            raise AssertionError("ReActProposal 罐头用尽")
        return self.proposals.pop(0)


def proposal(action: str, args: dict | None = None, thought: str = "推进当前任务"):
    from src.code.plan_loop_agent.contracts import ReActProposal

    return ReActProposal(thought=thought, action=action, args=args or {})


def test_d6_guidance_has_nine_fields_and_progress_ledger():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background")
    board = board_with(task)
    ledger = ProgressLedger()
    guide = build_guidance(board, task, ledger, overall_goal="完成复盘会文档")
    assert len(type(guide).model_fields) == 9
    assert guide.current_milestone.startswith("T1")
    assert "覆盖要点" in guide.done_when

    sig1 = signature("T1", "write_draft", {"content": "x"}, "draft")
    sig2 = signature("T1", "write_draft", {"content": "x"}, "draft")
    assert sig1 == sig2 and len(sig1) >= 8

    for i in (1, 2):
        log = judge_progress(task_state_stub("T1"), board,
                             previous_draft="x", previous_observations=1,
                             signature_value=f"sig-{i}", evidence="")
        ledger.append(log)
    assert ledger.no_progress_streak == NO_PROGRESS_LIMIT
    escalated = escalate(guide, ledger)
    assert "连续 2 步无实质进展" in escalated.suggested_strategy


def task_state_stub(task_id: str):
    from src.code.plan_loop_agent.contracts import ReactState

    return ReactState(task_id=task_id, step=1, draft="x", observations=["已观察"])


def test_d7_react_five_actions_and_draft_slot_separation():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=8)
    board = board_with(task)
    fake = ProposalFake([
        proposal("write_draft", {"content": LONG}),
        proposal("check_done_when"),
        proposal("submit"),
    ])
    ledger = ProgressLedger()
    guide = build_guidance(board, task, ledger)
    outcome = run_react(task, board, guide, fake, ledger=ledger)

    assert isinstance(outcome, ReactOutcome)
    assert outcome.kind == "pass"
    assert outcome.content == LONG
    assert board.slots["background"] is None       # 草稿与正式槽位分离
    assert any("check_done_when" in o for o in outcome.observations)
    assert outcome.steps == 3


def test_d7_duplicate_signature_is_rejected():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=5)
    board = board_with(task)
    fake = ProposalFake([proposal("check_done_when") for _ in range(5)])
    ledger = ProgressLedger()
    outcome = run_react(task, board, guide=build_guidance(board, task, ledger),
                        requester=fake, ledger=ledger)

    assert outcome.kind == "failed"
    assert outcome.steps == 5
    repeated = [o for o in outcome.observations if "重复签名" in o]
    assert len(repeated) == 4                       # 第一次执行，后四次被拒


def test_d7_budget_exit_and_ask_user():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=10, budget_s=10.0)
    board = board_with(task)
    clock = iter([0.0, 100.0, 200.0])
    fake = ProposalFake([proposal("check_done_when")])
    out = run_react(task, board, build_guidance(board, task), fake,
                    now_fn=lambda: next(clock))
    assert out.kind == "failed" and "react_budget_s" in out.reason

    clock2 = iter([0.0, 1.0])
    fake2 = ProposalFake([proposal("ask_user", {"question": "验收口径？"})])
    blocked = run_react(task, board, build_guidance(board, task), fake2,
                        now_fn=lambda: next(clock2))
    assert blocked.kind == "blocked" and blocked.question == "验收口径？"


class SplitFake:
    """拆任务罐头：始终返回同一份 tasks。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.progress = None

    def request(self, **kwargs):
        return kwargs["out_model"].model_validate(self.payload)


def test_d8_done_when_checkability_rejects_future_data():
    bad = {"tasks": [{
        "title": "转化分析", "deliverable": "一节方案",
        "done_when": ["上线后看转化率"], "result_slot": "background",
    }]}
    try:
        split_tasks("计划", SplitFake(bad), max_attempts=2)
    except RuntimeError as exc:
        assert "不可检查" in str(exc) and "上线后" in str(exc)
    else:
        raise AssertionError("语义型 done_when 应被程序退回重拆")


def test_d8_external_action_rewritten_and_granularity():
    payload = {"tasks": [{
        "title": "接入飞书", "deliverable": "写清接入方案要点",
        "done_when": ["仅凭正文可核对"], "result_slot": "background",
    }]}
    board, issues = split_tasks("计划", SplitFake(payload), max_attempts=1)
    assert "方案" in board.tasks[0].title
    assert any("已改写为方案" in i for i in issues)

    too_many = {"tasks": [{
        "title": "巨型任务", "deliverable": "一节方案",
        "done_when": [f"要点{i}" for i in range(7)], "result_slot": "background",
    }]}
    try:
        split_tasks("计划", SplitFake(too_many), max_attempts=1)
    except RuntimeError as exc:
        assert "超过 6 条" in str(exc)
    else:
        raise AssertionError("done_when 过多应触发 L9 粒度校验")


def test_d7_submit_accepts_explicit_loop_verify_fn():
    """QA Round 1 回归：显式注入 loop.verify 时 submit 不得抛 AttributeError。"""
    from src.code.plan_loop_agent.loop import verify as loop_verify

    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=5)
    board = board_with(task)
    fake = ProposalFake([
        proposal("write_draft", {"content": LONG}),
        proposal("submit"),
    ])
    outcome = run_react(task, board, build_guidance(board, task), fake,
                        verify_fn=loop_verify)
    assert outcome.kind == "pass"
    assert outcome.content == LONG
    assert board.slots["background"] is None
