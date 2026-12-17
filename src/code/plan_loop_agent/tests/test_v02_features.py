"""第 13 课 v0.2（D1–D3 / P0 F1–F8）增量测试——零凭据、伪 requester 离线。

不修改 v0.1 的 ``test_plan_loop.py``；本文件只覆盖 opt-in 新能力与修复点。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from src.code.plan_loop_agent import contracts as contracts_mod
from src.code.plan_loop_agent import loop as loop_mod
from src.code.plan_loop_agent import task_board as task_board_mod
from src.code.plan_loop_agent.contracts import (
    AskUserItem,
    LoopConfig,
    PlanDraft,
    PlanEditOp,
    Task,
    TaskBoard,
)
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop
from src.code.plan_loop_agent.pipeline import (
    assemble_board_document,
    run_plan_loop,
)
from src.code.plan_loop_agent.plan_mode import (
    PLAN_INSTRUCT,
    PLAN_SECTIONS,
    PlanModeSession,
    render_plan_document,
)
from src.code.plan_loop_agent.requester import OutputError
from src.code.plan_loop_agent.task_board import _DraftTask


LONG = "正文。" + "细" * 130   # 133 字：大于统一 policy 的 min_content=120


def gen(content: str = LONG, *, need_info: str = "", default: str = "") -> dict:
    return {
        "content": content,
        "summary": "一句话概要",
        "self_check": [{"criterion": "c", "met": True, "note": "n"}],
        "need_info": need_info,
        "need_info_default": default,
    }


def plan_done(content: str = "目标") -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {"目标": content}},
        ],
        "is_plan_completed": True,
        "ask_user": [],
    }


def plan_ask() -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {"目标": "复盘会"}},
        ],
        "is_plan_completed": False,
        "ask_user": [
            {"question": "排序方式？", "suggestion": [
                {"suggest_answer": "影响×置信度", "suggest_reason": "有依据", "recommand": True},
            ]},
            {"question": "负责人何时确认？", "suggestion": [
                {"suggest_answer": "当场确认", "suggest_reason": "决策人在场", "recommand": True},
            ]},
        ],
    }


def split_payload(slots: tuple[str, ...]) -> dict:
    tasks, deps = [], []
    for i, slot in enumerate(slots):
        tasks.append({
            "title": f"写作{slot}一节",
            "deliverable": f"{slot} 一节（200–300 字）",
            "done_when": ["覆盖要点"],
            "result_slot": slot,
            "depends_on": list(deps),
        })
        deps = [f"T{i + 1}"]
    return {"tasks": tasks}


class StageRequester:
    """按 instruct 分发的全链路伪请求器（不碰网络、不读凭据）。"""

    def __init__(self, *, plan: list[dict], split: dict, gen_outputs: list[dict]) -> None:
        self.plan = list(plan)
        self.split = split
        self.gen_outputs = list(gen_outputs)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs) -> object:
        payload = kwargs.get("payload", "")
        self.payloads.append(payload)
        instruct = kwargs.get("instruct", "")
        if "自检" in instruct:
            if not self.gen_outputs:
                raise AssertionError("生成罐头用尽（疑似多跑了一轮 loop）")
            data = self.gen_outputs.pop(0)
        elif "翻译" in instruct:
            data = self.split
        else:
            if not self.plan:
                raise AssertionError("Plan 罐头用尽")
            data = self.plan.pop(0)
        return kwargs["out_model"].model_validate(data)


class LoopFake:
    """Loop 用伪请求器：记录每次 payload，验证反馈随 payload 注入。"""

    def __init__(self, outputs: list[dict]) -> None:
        self.outputs = list(outputs)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs) -> GenerationOutput:
        self.payloads.append(kwargs["payload"])
        return GenerationOutput.model_validate(self.outputs.pop(0))


def two_task_board() -> TaskBoard:
    tasks = [
        Task(id="T1", title="背景", deliverable="背景一节", done_when=["含业务问题"],
             result_slot="background"),
        Task(id="T2", title="用户", deliverable="用户一节", done_when=["三类角色"],
             result_slot="users", depends_on=["T1"]),
    ]
    board = TaskBoard(tasks=tasks)
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)
    return board


# ---------- F1 / F7：续跑解耦 + re-ask 采纳 question_defaults ----------

def test_f1_f7_pipeline_continues_after_second_answer_and_uses_defaults():
    """两轮提问后仍要再跑 loop.run()，复活任务填到收敛；默认值来自 report。"""
    slots = ("background", "users", "scenarios")
    requester = StageRequester(
        plan=[plan_done()],
        split=split_payload(slots),
        gen_outputs=[
            gen(),                                                  # T1 pass
            gen("初稿", need_info="T2 缺范围？", default="默认T2"),   # T2 blocked
            gen(),                                                  # T2 pass（回答后续跑）
            gen("初稿", need_info="T3 缺口径？", default="默认T3"),   # T3 blocked
            gen(),                                                  # T3 pass（第二轮回答后续跑）
        ],
    )
    seen: list[AskUserItem] = []

    def answers(questions: list[AskUserItem]) -> dict[str, str]:
        seen.extend(questions)
        return {q.question: q.recommended_answer() for q in questions if q.recommended_answer()}

    result = run_plan_loop(
        "规划复盘会", requester=requester, answers_provider=answers,
        required_slots=set(slots),
    )

    assert [t.status for t in result.board.tasks] == ["done", "done", "done"]
    assert result.board.filled == 3
    assert result.report.finished_reason == "slots_filled"
    assert len(seen) == 2                       # 恰问两轮，按任务号去重
    assert seen[0].recommended_answer() == "默认T2"
    assert seen[1].recommended_answer() == "默认T3"
    assert result.extra["asked_tasks"] == {"T2", "T3"}


# ---------- F3：Plan 输出异常兜底 ----------

def test_f3_plan_output_error_falls_back_without_runtime_error():
    """连续 OutputError 不再抛 RuntimeError，按假设收口且 run() 能结束。"""
    class AlwaysBad:
        def __init__(self) -> None:
            self.calls = 0
            self.progress = None

        def request(self, **kwargs) -> object:
            self.calls += 1
            raise OutputError("罐头：连续坏输出")

    lines: list[str] = []
    bad = AlwaysBad()
    session = PlanModeSession("规划", bad, max_rounds=3, progress=lines.append)
    draft = session.run(lambda _qs: {})

    assert bad.calls == 2                       # 仍只重试一次（max_attempts 语义）
    assert session.completed
    assert draft.entries == {}
    assert session.warnings and any("按假设收口" in w for w in session.warnings)
    assert session.assumptions
    assert any("按假设收口" in line for line in lines)


# ---------- F4：假设与澄清回注下一轮 payload ----------

def test_f4_assumptions_and_clarified_reinjected_into_next_payload():
    requester = StageRequester(plan=[plan_ask(), plan_done()], split={}, gen_outputs=[])
    session = PlanModeSession("规划", requester, max_rounds=2)

    def answers(questions: list[AskUserItem]) -> dict[str, str]:
        return {questions[0].question: questions[0].recommended_answer()}  # 第二题跳过→假设

    session.run(answers)

    assert len(requester.payloads) >= 2
    second = requester.payloads[1]
    assert "已按假设收口" in second and "负责人何时确认？" in second
    assert "已澄清" in second and "排序方式？" in second


# ---------- F5：五段模板兼容旧 draft ----------

def test_f5_render_plan_document_has_all_template_titles_and_keeps_legacy_topics():
    draft = PlanDraft()
    draft.apply_ops([
        PlanEditOp(action="add", target_id="goal", content={"会议目标": "选出前 3"}),
        PlanEditOp(action="add", target_id="agenda", content={"验收标准": "有决议记录"}),
        PlanEditOp(action="add", target_id="legacy", content={"自定义冷门主题": "不丢内容"}),
    ])
    md = render_plan_document(draft, title="复盘会")

    for title in PLAN_SECTIONS:
        assert f"## {title}" in md
    assert "会议目标" in md and "选出前 3" in md      # 旧条目仍渲染
    assert "自定义冷门主题" in md and "不丢内容" in md  # 归不上段也不丢
    assert "风险与开放问题" in PLAN_INSTRUCT


# ---------- F2 / L12：部分交付 + 缺口清单文件 ----------

def test_f2_partial_assembly_and_gap_file(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    slots = ("background", "users", "scenarios", "value")
    requester = StageRequester(
        plan=[plan_done()],
        split=split_payload(slots),
        gen_outputs=[
            gen(), gen(),
            gen("初稿", need_info="缺少上线范围？", default="先按最小范围"),
        ],
    )
    result = run_plan_loop(
        "部分交付用例", requester=requester, answers_provider=None,
        required_slots=set(slots), allow_partial=True,
    )

    assert result.document and "## 缺口清单" in result.document
    assert "交付质量：partial" in result.document
    assert result.extra["quality"] in ("partial", "blocked")
    assert any("上线范围" in g for g in result.extra["gaps"])
    assert assemble_board_document(result.board, title="t") == ""  # v0.1 原逻辑不变

    gap_path = Path(result.extra["gaps_path"])
    assert gap_path.exists() and gap_path.name.endswith("_缺口清单.md")
    assert "上线范围" in gap_path.read_text(encoding="utf-8")


# ---------- F6：retryable 回 pending，轮迹可追溯 ----------

def test_f6_retryable_returns_pending_and_fills_after_redispatch():
    fake = LoopFake([
        gen("短"),   # retryable：正文过短
        gen(),       # 重派后 T1 pass
        gen(),       # T2 pass
    ])
    board = two_task_board()
    loop = TaskBoardLoop(
        board, fake,
        config=LoopConfig(max_attempts_per_task=2, max_rounds=6, stall_limit=99),
    )
    report = loop.run()

    assert report.finished_reason == "slots_filled"
    assert report.board.task("T1").status == "done"
    assert report.board.task("T1").attempts == 1
    retry_logs = [log for log in report.logs if log.verdict == "retryable"]
    assert retry_logs and "running→pending" in retry_logs[0].state_transition
    assert "正文过短" in fake.payloads[1]     # 反馈随 payload 注入，语义等价


# ---------- F8：两处引用同一常量源 ----------

def test_f8_length_policy_is_shared_source():
    assert loop_mod.LENGTH_POLICY is contracts_mod.LENGTH_POLICY
    assert task_board_mod.LENGTH_POLICY is contracts_mod.LENGTH_POLICY
    assert loop_mod.MIN_CONTENT == contracts_mod.LENGTH_POLICY.min_content
    field = _DraftTask.model_fields["deliverable"]
    assert any(
        getattr(m, "max_length", None) == contracts_mod.LENGTH_POLICY.deliverable_max
        for m in field.metadata
    )
    with pytest.raises(ValidationError):
        _DraftTask(
            title="t", deliverable="x" * (contracts_mod.LENGTH_POLICY.deliverable_max + 1),
            done_when=["x"], result_slot="s",
        )
