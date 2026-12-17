"""QA 独立验证（P1 D4–D11）：不复用工程师 test_p1_* 的断言路径。

覆盖工程师自测未充分覆盖的失败路径 / 边界 / 防死循环注入 / opt-in 接线。
零凭据、伪 requester/provider 离线；不改业务源码、不改既有测试文件。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.code.plan_loop_agent import contracts as C
from src.code.plan_loop_agent import pipeline as P
from src.code.plan_loop_agent.contracts import (
    INFO_DIMENSIONS,
    AskUserItem,
    BoardDocument,
    Gap,
    Guidance,
    InfoField,
    InfoFrame,
    LoopConfig,
    LoopReport,
    PlanConfirmResult,
    ProgressLog,
    ReActProposal,
    ReactState,
    ReviewVerdict,
    RoundLog,
    Suggestion,
    Task,
    TaskBoard,
    normalize_confirm,
    stable_signature,
)
from src.code.plan_loop_agent.fallback import (
    assemble_with_gaps as fb_assemble,
)
from src.code.plan_loop_agent.fallback import (
    classify_quality,
    finished,
    grade_verdict,
    should_replan,
)
from src.code.plan_loop_agent.guidance import (
    NO_PROGRESS_LIMIT,
    ProgressLedger,
    build_guidance,
    escalate,
    judge_progress,
    signature,
)
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop
from src.code.plan_loop_agent.pipeline import (
    assemble_board_document,
    assemble_with_gaps as p0_assemble,
    run_plan_loop,
)
from src.code.plan_loop_agent.plan_mode import (
    PlanModeSession,
    PlanRoundOutput,
    direct_generate,
    load_frame,
    rank_gaps,
    save_frame,
    should_plan_reasons,
)
from src.code.plan_loop_agent.react import run_react
from src.code.plan_loop_agent.requester import JsonRequester
from src.code.plan_loop_agent.task_board import SPLIT_INSTRUCT, split_tasks

LONG = "覆盖要点。" + "细" * 130
SHORT = "短"


# ---------------------------- helpers ----------------------------

def all_known_frame() -> InfoFrame:
    return InfoFrame(fields={d: InfoField(status="known", value="v") for d in INFO_DIMENSIONS})


def frame_with_unknown(*dims: str) -> InfoFrame:
    fields = {d: InfoField(status="known", value="v") for d in INFO_DIMENSIONS}
    for d in dims:
        fields[d] = InfoField(status="unknown")
    return InfoFrame(fields=fields)


def plan_done(topic: str = "目标") -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {topic: "可交付"}},
        ],
        "is_plan_completed": True,
        "ask_user": [],
    }


def gen(content: str = LONG, *, need_info: str = "", default: str = "") -> dict:
    return {
        "content": content, "summary": "一句话概要",
        "self_check": [{"criterion": "覆盖要点", "met": True, "note": "n"}],
        "need_info": need_info, "need_info_default": default,
    }


def split_payload(slots: tuple[str, ...], *, react_slot: str | None = None) -> dict:
    tasks, deps = [], []
    for i, slot in enumerate(slots, start=1):
        task = {
            "title": f"写作{slot}一节", "deliverable": f"{slot} 一节（200–300 字）",
            "done_when": ["覆盖要点"], "result_slot": slot, "depends_on": list(deps),
        }
        if react_slot and slot == react_slot:
            task.update({"execution_mode": "react", "max_steps": 4})
        tasks.append(task)
        deps = [f"T{i}"]
    return {"tasks": tasks}


def simple_board(*slots: str) -> TaskBoard:
    board = TaskBoard(tasks=[
        Task(id=f"T{i}", title=f"任务{slot}", deliverable=f"{slot}一节",
             done_when=["覆盖要点"], result_slot=slot)
        for i, slot in enumerate(slots, start=1)
    ])
    board.slots.update({s: None for s in slots})
    return board


class PlanFake:
    def __init__(self, outputs) -> None:
        self.outputs = list(outputs)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs):
        self.payloads.append(kwargs["payload"])
        return kwargs["out_model"].model_validate(self.outputs.pop(0))


class SplitFn:
    """把一份拆任务罐头包装成带 .request 的伪 JsonRequester。"""

    def __init__(self, payload) -> None:
        self.payload = payload
        self.progress = None

    def request(self, **kwargs):
        return kwargs["out_model"].model_validate(self.payload)


class SeqRequester:
    """按序吐出 ReActProposal / dict，并记录每次 payload。"""

    def __init__(self, proposals) -> None:
        self.items = list(proposals)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs):
        self.payloads.append(kwargs["payload"])
        return self.items.pop(0)


def proposal(action: str, args: dict | None = None) -> ReActProposal:
    return ReActProposal(thought="推进当前任务", action=action, args=args or {})


class StageFake:
    """按 instruct 分发 Plan / Split / Loop / ReAct 四类请求的伪请求器。"""

    def __init__(self, *, plan, split, gen_outputs, react_outputs=None) -> None:
        self.plan = list(plan)
        self.split = list(split)
        self.gen_outputs = list(gen_outputs)
        self.react_outputs = list(react_outputs or [])
        self.plan_calls = self.split_calls = self.gen_calls = self.react_calls = 0
        self.progress = None

    def request(self, **kwargs):
        instruct = kwargs.get("instruct", "")
        if "5 个 action" in instruct:
            self.react_calls += 1
            return kwargs["out_model"].model_validate(self.react_outputs.pop(0))
        if "自检" in instruct:
            self.gen_calls += 1
            return kwargs["out_model"].model_validate(self.gen_outputs.pop(0))
        if "翻译" in instruct:
            self.split_calls += 1
            return kwargs["out_model"].model_validate(self.split.pop(0))
        self.plan_calls += 1
        return kwargs["out_model"].model_validate(self.plan.pop(0))


# ============================ D4：契约 ============================

class TestD4Contracts:
    def test_info_field_known_or_assumption_requires_value(self):
        with pytest.raises(ValidationError):
            InfoField(status="known", value="")
        with pytest.raises(ValidationError):
            InfoField(status="assumption", value="   ")
        assert InfoField(status="unknown").value == ""

    def test_info_frame_rejects_extra_dimension_and_fills_missing(self):
        with pytest.raises(ValidationError):
            InfoFrame(fields={"goal": InfoField(status="known", value="x"),
                              "rogue": InfoField()})
        partial = InfoFrame(fields={"goal": InfoField(status="known", value="x")})
        assert set(partial.fields) == set(INFO_DIMENSIONS)

    def test_gap_score_bounds_and_program_calculation(self):
        with pytest.raises(ValidationError):
            Gap(dimension="goal", question="q", impact=4.0, uncertainty=1.0)
        with pytest.raises(ValidationError):
            Gap(dimension="goal", question="q", impact=1.0, uncertainty=1.5)
        gap = Gap(dimension="goal", question="q", impact=1.5, uncertainty=0.8, score=99.0)
        assert gap.score == pytest.approx(1.2)   # 模型自报 score 被程序覆盖

    def test_ask_user_at_most_one_recommand(self):
        two = [Suggestion(suggest_answer="a", suggest_reason="r", recommand=True),
               Suggestion(suggest_answer="b", suggest_reason="r", recommand=True)]
        with pytest.raises(ValidationError):
            AskUserItem(question="q", suggestion=two)
        one = AskUserItem(question="q", suggestion=two[:1], why="优先级冲突")
        assert one.recommended_answer() == "a" and one.why == "优先级冲突"

    def test_react_proposal_args_shape_and_action_whitelist(self):
        with pytest.raises(ValidationError):
            ReActProposal(thought="x", action="write_draft", args={})
        with pytest.raises(ValidationError):
            ReActProposal(thought="x", action="read_upstream", args={})
        with pytest.raises(ValidationError):
            ReActProposal(thought="x", action="ask_user", args={})
        with pytest.raises(ValidationError):
            ReActProposal(thought="x", action="delete_all", args={})
        assert C.REACT_ACTIONS == (
            "read_upstream", "write_draft", "check_done_when", "submit", "ask_user",
        )

    def test_guidance_progress_board_document_react_state_defaults(self):
        guide = Guidance(overall_goal="g", current_milestone="m", why_now="w",
                         done_when="d", upstream_summary="u", remaining_work="r",
                         suggested_strategy="s", avoid="a")
        assert guide.budget_left == 120.0
        with pytest.raises(ValidationError):
            Guidance(overall_goal="g")   # 九字段缺一不可

        log = ProgressLog(step=1, task_id="T1", action="write_draft")
        assert log.made_progress is False and log.signature == ""
        state = ReactState(task_id="T1")
        assert state.status == "running" and state.draft == ""
        doc = BoardDocument(document="正文", quality="partial")
        assert doc.gaps == [] and doc.slots == []
        with pytest.raises(ValidationError):
            BoardDocument(document="正文", quality="unknown")

    def test_task_new_fields_bounds_and_stable_signature(self):
        base = dict(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
        assert Task(**base).execution_mode == "direct"
        with pytest.raises(ValidationError):
            Task(**base, max_steps=0)
        with pytest.raises(ValidationError):
            Task(**base, max_steps=21)
        with pytest.raises(ValidationError):
            Task(**base, budget_s=0)
        assert stable_signature("T1", "a", {"x": 1}, "d") == stable_signature(
            "T1", "a", {"x": 1}, "d")
        assert stable_signature("T1", "a", {"x": 1}, "d") != stable_signature(
            "T1", "a", {"x": 2}, "d")

    def test_confirm_normalize_three_states_and_default(self):
        assert normalize_confirm(None).decision == "confirm"
        assert normalize_confirm("确认，按这个做").decision == "confirm"
        assert normalize_confirm("修改：补验收").decision == "modify"
        assert normalize_confirm("先按这个做").decision == "stop"
        assert isinstance(normalize_confirm("stop"), PlanConfirmResult)


# ============================ D5：should_plan / 决策门 ============================

class TestD5PlanDecision:
    @pytest.mark.parametrize("text,frame,expected", [
        ("写一份方案，验收标准：至少 3 条；目标或者范围二选一", all_known_frame(), "需求多解"),
        ("写一份方案，验收标准：至少 3 条", frame_with_unknown("goal"), "高影响缺口"),
        ("写一份方案，验收标准：至少 3 条", frame_with_unknown("scope"), "关键约束未知"),
        ("写一份方案，对接第三方系统，验收标准：至少 3 条", frame_with_unknown("dependencies"), "依赖外部系统"),
        ("写一份方案，目标明确", frame_with_unknown("acceptance"), "信息不足以定验收"),
    ])
    def test_five_should_plan_rules_each_trigger(self, text, frame, expected):
        need, reasons = should_plan_reasons(text, frame)
        assert need is True
        assert any(expected in r for r in reasons), (expected, reasons)

    def test_sufficient_info_direct_path_is_nonempty_and_auditable(self):
        text = "写一份方案，验收标准：至少 3 条行动项，不依赖外部系统。"
        need, reasons = should_plan_reasons(text, all_known_frame())
        assert need is False and reasons == []
        delivered = direct_generate(text, title="复盘会")
        assert delivered.quality == "full" and delivered.gaps == []
        assert "直接生成" in delivered.document
        assert "## 目标与范围" in delivered.document and text in delivered.document

    def test_rank_gaps_top_three_by_score_desc(self):
        frame = frame_with_unknown("goal", "scope", "users", "constraints", "deliverable")
        gaps = rank_gaps(frame, limit=3)
        assert len(gaps) == 3
        scores = [g.score for g in gaps]
        assert scores == sorted(scores, reverse=True)
        for g in gaps:
            assert g.score == pytest.approx(round(g.impact * g.uncertainty, 4))

    def test_frame_roundtrip_keeps_answers_and_assumptions(self, tmp_path):
        frame = InfoFrame.from_text("规划复盘会")
        frame.record_answer("验收标准是什么？", "至少 3 条行动项")
        frame.record_assumption("风险如何评估？")
        path = save_frame("qa-s1", frame, base_dir=tmp_path)
        restored = load_frame("qa-s1", base_dir=tmp_path)
        assert path.exists() and restored.model_dump_json() == frame.model_dump_json()
        assert "acceptance" not in [g.dimension for g in rank_gaps(restored)]
        assert any("按假设" in a for a in restored.assumptions())
        assert restored.clarified()["acceptance"].find("至少 3 条行动项") >= 0

    def test_confirm_gate_default_none_does_not_block(self):
        session = PlanModeSession("p", PlanFake([plan_done()]), max_rounds=2)
        session.run(lambda _: {})
        assert session.confirmation == "confirm" and session.completed
        assert "## 目标" in session.plan_document

    def test_confirm_gate_stop_and_modify_status(self):
        stopped = PlanModeSession("p", PlanFake([plan_done()]), max_rounds=2)
        stopped.run(lambda _: {}, confirm_provider=lambda doc: "先按这个做")
        assert stopped.confirmation == "stop" and stopped.completed

        # 第一次 modify 时 confirmation 已是 "modify"，provider 返回 "确认" 会提前收口；
        # 用计数保证第一回合返回修改、第二回合返回确认。
        revision = plan_done("验收")
        revision["edit_plan_draft_ops"][0]["action"] = "edit"
        fake2 = PlanFake([plan_done("目标"), revision])
        calls = []
        modified2 = PlanModeSession("p", fake2, max_rounds=3)
        modified2.run(lambda _: {}, confirm_provider=lambda doc: (
            calls.append(1) or ("修改：补验收" if len(calls) == 1 else "确认")
        ))
        assert len(calls) == 2 and modified2.confirmation == "confirm"


# ============================ D6：guidance ============================

class TestD6Guidance:
    def test_build_guidance_nine_nonempty_fields(self):
        board = simple_board("background", "users")
        board.task("T1").status = "done"
        board.slots["background"] = "上游正文"
        task = board.task("T2")
        task.depends_on = ["T1"]     # 声明依赖后上游摘要才可见
        guide = build_guidance(board, task, overall_goal="完成文档", budget_left=7.5)
        assert set(type(guide).model_fields) == {
            "overall_goal", "current_milestone", "why_now", "done_when",
            "upstream_summary", "remaining_work", "suggested_strategy", "avoid",
            "budget_left",
        }
        for field in type(guide).model_fields:
            if field != "budget_left":
                assert str(getattr(guide, field)).strip(), field
        assert "上游正文" in guide.upstream_summary
        assert guide.budget_left == 7.5

    def test_signature_stability_and_judge_no_progress(self):
        sig = signature("T1", "write_draft", {"content": "x"}, "d")
        assert sig == signature("T1", "write_draft", {"content": "x"}, "d")
        assert sig != signature("T1", "write_draft", {"content": "x"}, "d2")

        board = simple_board("background")
        state = ReactState(task_id="T1", step=1, draft="x", observations=["已观察"])
        log = judge_progress(state, board, previous_draft="x", previous_observations=1)
        assert log.made_progress is False and log.signature == ""
        grew = judge_progress(state, board, previous_draft="", previous_observations=0)
        assert grew.made_progress is True

    def test_k_two_no_progress_escalates_via_build_guidance(self):
        board = simple_board("background")
        task = board.task("T1")
        ledger = ProgressLedger()
        base = build_guidance(board, task, ledger)
        for i in range(NO_PROGRESS_LIMIT):
            ledger.append(ProgressLog(step=i + 1, task_id="T1", action="noop",
                                      made_progress=False, signature=f"s{i}"))
        assert ledger.no_progress_streak == 2
        escalated = build_guidance(board, task, ledger)
        assert "连续 2 步无实质进展" in escalated.suggested_strategy
        again = escalate(escalated, ledger)
        assert again.suggested_strategy.count("连续 2 步无实质进展") == 1   # 幂等


# ============================ D7：ReAct（防死循环重点） ============================

class TestD7React:
    def _task(self, **kw) -> Task:
        return Task(id="T1", title="写背景", deliverable="背景一节",
                    done_when=["覆盖要点"], result_slot="background",
                    execution_mode="react", **kw)

    def test_write_draft_only_touches_state_and_submit_pass_returns_content(self):
        task = self._task(max_steps=4)
        board = simple_board("background")
        fake = SeqRequester([proposal("write_draft", {"content": LONG}), proposal("submit")])
        outcome = run_react(task, board, build_guidance(board, task), fake,
                            verify_fn=lambda t, o: ReviewVerdict(kind="pass"))
        assert outcome.kind == "pass" and outcome.content == LONG
        assert board.slots["background"] is None   # 草稿 ≠ 正式槽位

    def test_submit_not_pass_never_writes_formal_slot(self):
        task = self._task(max_steps=2)
        board = simple_board("background")
        fake = SeqRequester([proposal("write_draft", {"content": LONG}), proposal("submit")])
        outcome = run_react(
            task, board, build_guidance(board, task), fake,
            verify_fn=lambda t, o: ReviewVerdict(kind="retryable", feedback="草稿缺要点"),
        )
        assert outcome.kind == "failed"
        assert board.slots["background"] is None
        assert any("submit 被程序拒绝" in o for o in outcome.observations)

    def test_illegal_action_rejected_at_request_boundary(self):
        task = self._task(max_steps=3)
        board = simple_board("background")
        requester = JsonRequester(requester=lambda payload, instruct: {
            "thought": "x", "action": "delete_all", "args": {},
        })
        outcome = run_react(task, board, build_guidance(board, task), requester)
        assert outcome.kind == "failed" and "react_propose_error" in outcome.reason

    def test_dead_loop_same_args_must_terminate(self):
        """连续同 args 重复 check_done_when：必在 max_steps 内退出。"""
        task = self._task(max_steps=6)
        board = simple_board("background")
        fake = SeqRequester([proposal("check_done_when") for _ in range(6)])
        outcome = run_react(task, board, build_guidance(board, task), fake)
        assert outcome.kind == "failed" and outcome.steps == 6
        repeated = [o for o in outcome.observations if "重复签名" in o]
        assert len(repeated) == 5

    def test_dead_loop_same_write_draft_args_must_terminate(self):
        """连续同内容 write_draft：草稿稳定后签名重复，必退，且不写槽位。"""
        task = self._task(max_steps=6)
        board = simple_board("background")
        fake = SeqRequester([proposal("write_draft", {"content": "同样内容" * 20})
                             for _ in range(6)])
        outcome = run_react(task, board, build_guidance(board, task), fake)
        assert outcome.kind == "failed" and outcome.steps == 6
        assert board.slots["background"] is None
        assert sum("重复签名" in o for o in outcome.observations) >= 3

    def test_no_progress_k_steps_injects_escalation_into_payload(self):
        task = self._task(max_steps=1)
        board = simple_board("background")
        ledger = ProgressLedger()
        for i in range(2):
            ledger.append(ProgressLog(step=i + 1, task_id="T1", action="noop",
                                      made_progress=False, signature=f"s{i}"))
        fake = SeqRequester([proposal("check_done_when")])
        run_react(task, board, build_guidance(board, task), fake, ledger=ledger)
        assert "连续 2 步无实质进展" in fake.payloads[0]

    def test_double_budget_both_exit_paths(self):
        task = self._task(max_steps=10, budget_s=1.0)
        board = simple_board("background")
        fake = SeqRequester([proposal("check_done_when")])
        out = run_react(task, board, build_guidance(board, task), fake,
                        now_fn=iter([0.0, 100.0]).__next__)
        assert out.kind == "failed" and "react_budget_s" in out.reason

        task2 = self._task(max_steps=3)
        fake2 = SeqRequester([proposal("check_done_when") for _ in range(3)])
        out2 = run_react(task2, board, build_guidance(board, task2), fake2)
        assert out2.kind == "failed" and out2.steps == 3

    def test_ask_user_turns_blocked_without_writing_slot(self):
        task = self._task(max_steps=3)
        board = simple_board("background")
        fake = SeqRequester([proposal("ask_user", {"question": "验收口径？"})])
        out = run_react(task, board, build_guidance(board, task), fake)
        assert out.kind == "blocked" and out.question == "验收口径？"
        assert board.slots["background"] is None


# ============================ D8：task_board ============================

class TestD8TaskBoard:
    def test_done_when_rejected_with_reason_fed_back_on_retry(self):
        class RetryFake:
            def __init__(self):
                self.payloads = []
                self.progress = None
                self.n = 0

            def request(self, **kwargs):
                self.payloads.append(kwargs["payload"])
                self.n += 1
                if self.n == 1:
                    data = {"tasks": [{
                        "title": "转化分析", "deliverable": "一节方案",
                        "done_when": ["上线后看转化率"], "result_slot": "background",
                    }]}
                else:
                    data = {"tasks": [{
                        "title": "转化分析", "deliverable": "一节方案",
                        "done_when": ["正文列出三条口径"], "result_slot": "background",
                    }]}
                return kwargs["out_model"].model_validate(data)

        fake = RetryFake()
        board, _ = split_tasks("计划", fake, max_attempts=2)
        assert len(fake.payloads) == 2
        assert "上线后" in fake.payloads[1] and "不可检查" in fake.payloads[1]
        assert board.tasks[0].done_when == ["正文列出三条口径"]

    def test_external_action_rewritten_with_issue_trace(self):
        payload = {"tasks": [{
            "title": "接入飞书", "deliverable": "写清接入方案要点",
            "done_when": ["仅凭正文可核对"], "result_slot": "background",
        }]}

        board, issues = split_tasks("计划", SplitFn(payload), max_attempts=1)
        title = board.tasks[0].title
        assert "方案" in title and "仅写方案" in title
        assert any("接入飞书" in i and "改写为方案" in i for i in issues)

    def test_granularity_and_same_slot_merge_dep_normalization(self):
        too_many = {"tasks": [{
            "title": "巨型任务", "deliverable": "一节方案",
            "done_when": [f"要点{i}" for i in range(7)], "result_slot": "background",
        }]}
        with pytest.raises(RuntimeError, match="超过 6 条"):
            split_tasks("计划", SplitFn(too_many), max_attempts=1)

        merged = {"tasks": [
            {"title": "背景上", "deliverable": "上半", "done_when": ["要点A"],
             "result_slot": "background"},
            {"title": "背景下", "deliverable": "下半", "done_when": ["要点B"],
             "result_slot": "background"},
        ]}
        board, issues = split_tasks("计划", SplitFn(merged), max_attempts=1)
        assert len(board.tasks) == 1
        assert "背景上" in board.tasks[0].title and "背景下" in board.tasks[0].title
        assert set(board.tasks[0].done_when) == {"要点A", "要点B"}
        assert any("同槽位" in i for i in issues)

        deps_payload = {"tasks": [
            {"title": "T1", "deliverable": "一", "done_when": ["要点A"],
             "result_slot": "background"},
            {"title": "T2", "deliverable": "二", "done_when": ["要点B"],
             "result_slot": "users", "depends_on": ["1"]},
            {"title": "T3", "deliverable": "三", "done_when": ["要点C"],
             "result_slot": "acceptance", "depends_on": ["t2"]},
            {"title": "T4", "deliverable": "四", "done_when": ["要点D"],
             "result_slot": "risks", "depends_on": ["background"]},
        ]}
        board2, _ = split_tasks("计划", SplitFn(deps_payload), max_attempts=1)
        assert [t.depends_on for t in board2.tasks] == [[], ["T1"], ["T2"], ["T1"]]

    def test_original_twelve_rules_still_present(self):
        for i in range(1, 13):
            assert f"{i}." in SPLIT_INSTRUCT, f"规则 {i} 丢失"


# ============================ D9：loop ============================

class TestD9Loop:
    def test_select_prefers_independent_task_when_upstream_blocked(self):
        board = simple_board("background", "users", "risks")
        board.task("T1").status = "blocked"
        board.task("T2").depends_on = ["T1"]
        loop = TaskBoardLoop(board, SeqRequester([GenerationOutput(
            content=LONG, summary="s", self_check=[{"criterion": "覆盖要点", "met": True}],
        )]), config=LoopConfig(max_rounds=4, stall_limit=99))
        assert loop.select().id == "T3"
        report = loop.run()
        assert report.board.task("T3").status == "done"
        assert report.board.slots["risks"] == LONG
        assert report.board.task("T2").status == "blocked"

    def test_upstream_rerun_invalidates_downstream(self):
        board = simple_board("background", "users")
        board.task("T2").depends_on = ["T1"]
        board.task("T2").status = "done"
        board.slots["background"] = "旧背景"
        board.slots["users"] = "旧用户"
        loop = TaskBoardLoop(board, SeqRequester([GenerationOutput(
            content=LONG, summary="s", self_check=[{"criterion": "覆盖要点", "met": True}],
        )]), config=LoopConfig(max_rounds=1, stall_limit=99))
        report = loop.run()
        assert report.board.slots["background"] == LONG
        assert report.board.slots["users"] is None
        assert report.board.task("T2").status == "pending"

    def test_state_transitions_and_convergence_reasons(self):
        fake = SeqRequester([
            GenerationOutput(content=SHORT, summary="s",
                             self_check=[{"criterion": "覆盖要点", "met": True}]),
            GenerationOutput(content=LONG, summary="s",
                             self_check=[{"criterion": "覆盖要点", "met": True}]),
        ])
        board = simple_board("background")
        loop = TaskBoardLoop(board, fake, config=LoopConfig(max_rounds=3, stall_limit=99))
        report = loop.run()
        assert [l.state_transition for l in report.logs] == [
            "running→pending(attempts=1)", "running→done",
        ]
        assert report.finished_reason == "slots_filled"

        fatal_board = simple_board("background")
        fatal_fake = SeqRequester([GenerationOutput(
            content="已上线该系统。" + "细" * 130, summary="s",
            self_check=[{"criterion": "覆盖要点", "met": True}],
        )])
        fatal = TaskBoardLoop(fatal_board, fatal_fake,
                              config=LoopConfig(max_rounds=2, stall_limit=99)).run()
        assert fatal.logs[0].state_transition.startswith("running→blocked(fatal")
        assert fatal.violations

        terminal = simple_board("background", "users")
        terminal.task("T1").status = "done"
        terminal.slots["background"] = "x"
        terminal.task("T2").status = "blocked"
        assert TaskBoardLoop(terminal, SeqRequester([]),
                             config=LoopConfig()).run().finished_reason == "all_terminal"
        assert TaskBoardLoop(simple_board("background"), SeqRequester([]),
                             config=LoopConfig(max_rounds=0)).run().finished_reason == "budget"
        assert TaskBoardLoop(simple_board("background"), SeqRequester([]),
                             config=LoopConfig(stall_limit=0)).run().finished_reason == "stall"


# ============================ D10：fallback ============================

class TestD10Fallback:
    def test_should_replan_direction_change_ratio_and_fatal(self):
        board = simple_board("background", "users")
        report = LoopReport(board=board, logs=[
            RoundLog(round=1, action="generate", note="用户提出计划方向变化"),
        ])
        need, path, _ = should_replan(board, report, max_replan=1)
        assert need and path == "plan_to_plan"

        for t in board.tasks:
            t.status = "blocked"
        need, path, reason = should_replan(board, None, max_replan=1)
        assert need and path == "plan_to_plan" and "blocked" in reason
        assert should_replan(board, None, max_replan=0)[0] is False

        fatal_report = LoopReport(board=board, violations=["T1 声称已上线"])
        need, path, _ = should_replan(board, fatal_report, max_replan=1)
        assert need and path == "replan_board"

    def test_graded_verdict_minimum_pass_target_annotation(self):
        task = Task(id="T1", title="t", deliverable="d", done_when=["基础"],
                    result_slot="s", minimum_done_when=["及格"],
                    target_done_when=["理想"])
        output = GenerationOutput(content=LONG, summary="s", self_check=[
            {"criterion": "及格", "met": True}, {"criterion": "基础", "met": True},
        ])
        verdict = grade_verdict(task, output, ReviewVerdict(kind="pass"))
        assert verdict.kind == "pass" and "理想" in verdict.feedback

        low = GenerationOutput(content=LONG, summary="s", self_check=[
            {"criterion": "及格", "met": False}, {"criterion": "基础", "met": True},
        ])
        assert grade_verdict(task, low, ReviewVerdict(kind="pass")).kind == "retryable"

    def test_quality_three_levels_and_finished(self):
        full = simple_board("background")
        full.task("T1").status = "done"
        full.slots["background"] = "x"
        assert classify_quality(full) == "full"

        partial = simple_board("background", "users")
        partial.task("T1").status = "done"
        partial.slots["background"] = "x"
        assert classify_quality(partial) == "partial"

        blocked = simple_board("background")
        assert classify_quality(blocked) == "blocked"
        assert finished(full) == (True, "full")
        assert finished(partial) == (False, "")

    def test_fallback_assemble_reuses_p0_implementation(self):
        board = simple_board("background")
        board.slots["background"] = "正文"
        kwargs = dict(board=board, summaries={}, title="T")
        assert fb_assemble(**kwargs).document == p0_assemble(**kwargs).document


# ============================ D11：pipeline 串接 ============================

SUFFICIENT = (
    "写一份 300-500 字复盘会方案，目标明确，包含背景与用户，技术栈不限，"
    "交付物为文档，验收标准：至少 3 条行动项，不依赖外部系统。"
)


class TestD11Pipeline:
    def test_default_all_switches_off_equals_p0(self):
        from src.code.product_agent.contracts import SECTION_KEYS

        requester = StageFake(plan=[plan_done()], split=[split_payload(tuple(SECTION_KEYS))],
                              gen_outputs=[gen() for _ in SECTION_KEYS])
        result = run_plan_loop("规划一份产品设计文档", requester=requester)
        assert "should_plan" not in result.extra
        assert "frame_path" not in result.extra
        assert result.extra["plan_confirmation"] == "confirm"
        assert all(t.execution_mode == "direct" for t in result.board.tasks)
        assert requester.plan_calls == 1 and requester.split_calls == 1
        assert requester.gen_calls == len(SECTION_KEYS)
        assert "# 产品设计文档" in result.document
        assert result.document.startswith("# 产品设计文档\n")
        assert "## 缺口清单" not in result.document   # P0 路径不产出带缺口组装的新段落

    def test_enable_react_switch_controls_dispatch(self):
        react_split = split_payload(("background",), react_slot="background")
        on = StageFake(plan=[plan_done()], split=[react_split],
                       gen_outputs=[], react_outputs=[
                           {"thought": "写", "action": "write_draft", "args": {"content": LONG}},
                           {"thought": "提", "action": "submit", "args": {}},
                       ])
        result_on = run_plan_loop("规划复盘会", requester=on, enable_react=True,
                                  required_slots={"background"})
        assert on.react_calls == 2 and on.gen_calls == 0
        assert result_on.board.slots["background"] == LONG

        off = StageFake(plan=[plan_done()], split=[react_split], gen_outputs=[gen()])
        result_off = run_plan_loop("规划复盘会", requester=off,
                                   required_slots={"background"})
        assert off.react_calls == 0 and off.gen_calls == 1
        assert all(t.execution_mode == "direct" for t in result_off.board.tasks)

    def test_confirm_gate_modify_loops_back_to_plan(self):
        revision = plan_done("验收")
        revision["edit_plan_draft_ops"][0]["action"] = "edit"
        requester = StageFake(plan=[plan_done("目标"), revision],
                              split=[split_payload(("background",))], gen_outputs=[gen()])
        calls = []
        result = run_plan_loop(
            "规划复盘会", requester=requester, required_slots={"background"},
            confirm_provider=lambda doc: (calls.append(1) or (
                "修改：补验收" if len(calls) == 1 else "确认")),
        )
        assert len(calls) == 2 and requester.plan_calls == 2
        assert requester.split_calls == 1 and requester.gen_calls == 1
        assert result.extra["plan_confirmation"] == "confirm"

    def test_should_plan_direct_path_skips_downstream_stages(self):
        requester = StageFake(plan=[], split=[], gen_outputs=[])
        result = run_plan_loop(SUFFICIENT, requester=requester,
                               use_should_plan=True, required_slots={"direct"})
        assert result.extra["should_plan"] is False
        assert result.extra["quality"] == "full"
        assert "直接生成" in result.document
        assert (requester.plan_calls, requester.split_calls, requester.gen_calls) == (0, 0, 0)

    def test_all_optins_end_to_end_and_frame_persisted(self, tmp_path):
        requester = StageFake(
            plan=[plan_done()], split=[split_payload(("background", "users"))],
            gen_outputs=[gen(), gen()],
        )
        result = run_plan_loop(
            "规划复盘会，验收标准：至少 3 条行动项，覆盖背景与用户",
            requester=requester, use_should_plan=True, enable_react=True,
            enable_replan=False, confirm_provider=lambda doc: "确认",
            allow_partial=True, session_id="qa-full", frame_dir=tmp_path,
            template={"background": "背景", "users": "用户"},
            required_slots={"background", "users"},
        )
        assert result.extra["should_plan"] is True
        assert result.extra["plan_confirmation"] == "confirm"
        assert result.extra["quality"] == "full"
        assert Path(result.extra["frame_path"]).exists()
        assert "## 背景" in result.document and "## 用户" in result.document
        assert requester.plan_calls == 1 and requester.split_calls == 1

    def test_legacy_template_mapping_controls_strict_assembly(self):
        requester = StageFake(plan=[plan_done()], split=[split_payload(("background",))],
                              gen_outputs=[gen()])
        result = run_plan_loop("规划复盘会", requester=requester,
                               template={"background": "背景"},
                               required_slots={"background"})
        assert result.board.template.titles == {"background": "背景"}
        assert result.document and "## 背景" in result.document


# ============================ 轨道三：全局一致性 ============================

class TestGlobalConsistency:
    def test_compileall_and_no_circular_import(self):
        module_dir = Path(C.__file__).resolve().parent
        root = Path(__file__).resolve().parents[4]
        r = subprocess.run([sys.executable, "-m", "compileall", "-q", str(module_dir)],
                           cwd=str(root), capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        code = ("import src.code.plan_loop_agent.react, "
                "src.code.plan_loop_agent.fallback, "
                "src.code.plan_loop_agent.pipeline, "
                "src.code.plan_loop_agent.loop")
        r2 = subprocess.run([sys.executable, "-c", code], cwd=str(root),
                            capture_output=True, text=True)
        assert r2.returncode == 0, r2.stderr
