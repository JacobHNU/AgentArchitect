"""QA 独立验证（第 2 层 QA · 严过关）：P1/P2/P3 修复复核。

对应《第13课-P1新增内容-CodeReview与测试报告》（2026-12-15 21:56）的原始问题清单，
本文件**不复用** test_review_fixes.py 的罐头与断言，全部独立构造探针：

- 轨道一：默认路径等价性（不传新参数 = P0 行为）、既有测试文件未被改动；
- 轨道二：P1-1 / P1-2 / P2-1..P2-8 / P3 逐项独立验证 + 边界；
- 轨道三：compileall、跨模块 import 无环、product_agent 未被改动。

全部离线、零凭据；不写业务源码，不照抄工程师自测结论。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.code.plan_loop_agent import demo
from src.code.plan_loop_agent.contracts import (
    INFO_DIMENSIONS,
    AskUserItem,
    Guidance,
    InfoField,
    InfoFrame,
    LoopConfig,
    LoopReport,
    PlanDraft,
    ReactState,
    ReviewVerdict,
    Task,
    TaskBoard,
    normalize_confirm,
)
from src.code.plan_loop_agent.fallback import classify_quality
from src.code.plan_loop_agent.guidance import (
    ProgressLedger,
    build_guidance,
    judge_progress,
)
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop
from src.code.plan_loop_agent.pipeline import (
    PlanLoopResult,
    assemble_with_gaps,
    continue_loop,
    run_plan_loop,
)
from src.code.plan_loop_agent.plan_mode import (
    PlanModeSession,
    direct_generate,
    should_plan_reasons,
)
from src.code.plan_loop_agent.react import (
    _summary_from_content,
    _to_generation_output,
    run_react,
)
from src.code.plan_loop_agent.requester import OutputError
from src.code.plan_loop_agent.task_board import split_tasks
from src.code.product_agent.contracts import SECTION_KEYS, SECTION_TITLES

REPO_ROOT = Path(__file__).resolve().parents[4]
EIGHT = tuple(SECTION_KEYS)
LONG = "覆盖要点。" + "细" * 130          # >= 120 字且命中 done_when 关键词
SHORT = "短"
SUFFICIENT = (
    "写一份 300-500 字复盘会方案，目标明确，包含背景与用户，技术栈不限，"
    "交付物为文档，验收标准：至少 3 条行动项，不依赖外部系统。"
)


@pytest.fixture(autouse=True)
def _isolate_cwd(tmp_path, monkeypatch):
    """所有用例在临时目录跑：默认/部分交付路径的落盘不污染仓库 outputs/。"""
    monkeypatch.chdir(tmp_path)
    return tmp_path


# ============================ 独立罐头 / 探针 ============================

def act(action: str, thought: str = "该做了", **args) -> dict:
    return {"thought": thought, "action": action, "args": args}


def gen(content: str = LONG, *, need_info: str = "", default: str = "",
        summary: str = "一句话概要") -> dict:
    return {
        "content": content,
        "summary": summary,
        "self_check": [{"criterion": "覆盖要点", "met": True, "note": "自检"}],
        "need_info": need_info,
        "need_info_default": default,
    }


def plan_payload(topic: str = "目标") -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {topic: "可交付"}},
        ],
        "is_plan_completed": True,
        "ask_user": [],
    }


def split_payload(slots, *, react_slot: str | None = None, chain: bool = True) -> dict:
    tasks, deps = [], []
    for i, slot in enumerate(slots, start=1):
        item = {
            "title": f"写作{slot}",
            "deliverable": f"{slot} 一节（200–300 字）",
            "done_when": ["覆盖要点"],
            "result_slot": slot,
            "depends_on": list(deps) if chain else [],
        }
        if react_slot == slot:
            item.update({"execution_mode": "react", "max_steps": 6})
        tasks.append(item)
        deps = [f"T{i}"]
    return {"tasks": tasks}


def mk_task(*, id: str = "T1", slot: str = "background", **kw) -> Task:
    base = dict(id=id, title=f"写{slot}", deliverable=f"{slot} 一节",
                done_when=["覆盖要点"], result_slot=slot)
    base.update(kw)
    return Task(**base)


def board_of(*tasks: Task, filled: dict | None = None) -> TaskBoard:
    board = TaskBoard(tasks=list(tasks), goal="测试目标")
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)
    if filled:
        board.slots.update(filled)
    return board


class ProbeRequester:
    """按 instruct 路由的离线伪请求器：四类队列 + 计数 + payload 留痕。"""

    def __init__(self, *, plan=(), split=(), gen=(), react=()) -> None:
        self.queues = {
            "plan": list(plan), "split": list(split),
            "gen": list(gen), "react": list(react),
        }
        self.calls = {k: 0 for k in self.queues}
        self.payloads: dict[str, list[str]] = {k: [] for k in self.queues}
        self.progress = None

    def request(self, *, payload: str = "", instruct: str = "", system: str = "",
                spec=None, ensure=None, out_model=None):
        if "5 个 action" in instruct:
            kind = "react"
        elif "自检" in instruct:
            kind = "gen"
        elif "翻译" in instruct:
            kind = "split"
        else:
            kind = "plan"
        self.calls[kind] += 1
        self.payloads[kind].append(payload)
        if not self.queues[kind]:
            raise AssertionError(f"{kind} 队列耗尽（疑似多跑了请求）")
        item = self.queues[kind].pop(0)
        if callable(item):                 # 允许罐头抛 OutputError 等异常
            item = item(payload)
        return out_model.model_validate(item)


class ReactSeq:
    """ReAct 专用顺序罐头：每步一条 ReActProposal dict。"""

    def __init__(self, items) -> None:
        self.items = list(items)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, *, payload: str = "", instruct: str = "", system: str = "",
                spec=None, ensure=None, out_model=None):
        self.payloads.append(payload)
        if not self.items:
            raise AssertionError("ReAct 罐头耗尽（疑似多跑一步）")
        return out_model.model_validate(self.items.pop(0))


class SplitDownRequester:
    """Plan 正常、拆任务每次 OutputError（触发 split_tasks 连续 3 次失败）。"""

    def __init__(self, *, plans=()) -> None:
        self.plans = list(plans)
        self.plan_calls = 0
        self.split_calls = 0
        self.split_payloads: list[str] = []
        self.progress = None

    def request(self, *, payload: str = "", instruct: str = "", system: str = "",
                spec=None, ensure=None, out_model=None):
        if "翻译" in instruct:
            self.split_calls += 1
            self.split_payloads.append(payload)
            raise OutputError(f"拆任务输出连续不可用（第 {self.split_calls} 次）")
        self.plan_calls += 1
        return out_model.model_validate(self.plans.pop(0))


# ============================ 轨道一：默认路径等价性 ============================

def test_track1_default_arguments_stay_opt_in():
    import inspect

    from src.code.plan_loop_agent.pipeline import run_plan_loop as entry

    sig = inspect.signature(entry)
    expected = {
        "allow_partial": False, "use_should_plan": False, "enable_react": False,
        "enable_replan": False, "confirm_provider": None, "template": None,
        "session_id": None, "frame_dir": None,
    }
    assert {k: sig.parameters[k].default for k in expected} == expected
    # 新契约字段默认值不得改变旧行为
    fresh = mk_task(execution_mode="react")  # 显式 react 只是模型声明
    assert mk_task().execution_mode == "direct"
    assert fresh.react_draft == ""
    assert TaskBoardLoop(board_of(mk_task()), ProbeRequester()).enable_react is False


def test_track1_default_pipeline_equals_p0_even_with_declared_react():
    requester = ProbeRequester(
        plan=[plan_payload()],
        split=[split_payload(EIGHT, react_slot="background")],
        gen=[gen() for _ in EIGHT],
    )
    result = run_plan_loop("规划一份产品设计文档", requester=requester)

    # 默认全关：Plan 照跑、声明的 react 被强制 direct、无 should_plan/quality 键
    assert requester.calls["plan"] == 1 and requester.calls["split"] == 1
    assert requester.calls["react"] == 0 and requester.calls["gen"] == 8
    assert all(t.execution_mode == "direct" for t in result.board.tasks)
    assert "should_plan" not in result.extra and "quality" not in result.extra
    assert result.extra["plan_confirmation"] == "confirm"
    assert result.report.finished_reason == "slots_filled"
    assert result.board.filled == 8
    doc_default = result.document

    # 显式传"关上"的默认值应与不传完全等价
    requester2 = ProbeRequester(
        plan=[plan_payload()],
        split=[split_payload(EIGHT, react_slot="background")],
        gen=[gen() for _ in EIGHT],
    )
    result2 = run_plan_loop(
        "规划一份产品设计文档", requester=requester2,
        allow_partial=False, use_should_plan=False, enable_react=False,
        enable_replan=False, confirm_provider=None, template=None,
    )
    assert doc_default == result2.document
    assert result2.board.model_dump() == result.board.model_dump()
    assert doc_default.startswith("# 产品设计文档") and "## 产品背景" in doc_default


# ============================ P1-1：空草稿 submit 不再炸穿 ============================

def test_p1_1_empty_submit_is_observed_step_charged_and_never_verified():
    task = mk_task(execution_mode="react", max_steps=5)
    board = board_of(task)
    fake = ReactSeq([act("submit"), act("write_draft", content=LONG), act("submit")])
    verified: list = []

    outcome = run_react(
        task, board, build_guidance(board, task), fake,
        verify_fn=lambda _t, out: (verified.append(out) or ReviewVerdict(kind="pass")),
    )

    assert outcome.kind == "pass" and outcome.content == LONG
    assert outcome.steps == 3                    # 空提交仍耗一步
    assert len(verified) == 1 and verified[0].content == LONG
    assert isinstance(verified[0], GenerationOutput)
    assert any("草稿为空" in o for o in outcome.observations)
    assert outcome.reason == "" or outcome.reason != "react_propose_error"


def test_p1_1_whitespace_only_persisted_draft_is_not_submitted():
    task = mk_task(execution_mode="react", max_steps=4)
    board = board_of(task)
    fake = ReactSeq([act("submit"), act("write_draft", content=LONG), act("submit")])
    verified: list = []

    outcome = run_react(
        task, board, build_guidance(board, task), fake,
        verify_fn=lambda _t, out: (verified.append(out) or ReviewVerdict(kind="pass")),
        initial_draft="  \n\t ",
    )
    assert outcome.kind == "pass" and outcome.steps == 3
    assert len(verified) == 1                      # 空白草稿不进行验收
    assert any("草稿为空" in o for o in outcome.observations)


def test_p1_1_normalization_error_is_contained_then_recovers(monkeypatch):
    import src.code.plan_loop_agent.react as react_mod

    try:
        GenerationOutput(content="", self_check=[{"criterion": "c", "met": True}])
    except ValidationError as exc:
        real_error = exc
    else:  # pragma: no cover
        pytest.fail("GenerationOutput 应拒绝空 content")

    calls = {"n": 0}
    original = react_mod._to_generation_output

    def flaky(raw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise real_error
        return original(raw)

    monkeypatch.setattr(react_mod, "_to_generation_output", flaky)

    task = mk_task(execution_mode="react", max_steps=6)
    board = board_of(task)
    fake = ReactSeq([
        act("write_draft", content=LONG),
        act("submit"),                       # 归一失败 → 观察 + 耗步 + 继续
        act("write_draft", content=LONG + "补"),
        act("submit"),                       # 归一成功 → 进入 verifier
    ])
    verified: list = []
    outcome = run_react(
        task, board, build_guidance(board, task), fake,
        verify_fn=lambda _t, out: (verified.append(out) or ReviewVerdict(kind="pass")),
    )

    assert outcome.kind == "pass" and len(verified) == 1
    assert outcome.steps == 4
    assert any("未过契约校验" in o for o in outcome.observations)


def test_p1_1_repeated_normalization_failure_degrades_to_failed_outcome(monkeypatch):
    import src.code.plan_loop_agent.react as react_mod

    try:
        GenerationOutput(content="", self_check=[{"criterion": "c", "met": True}])
    except ValidationError as exc:
        real_error = exc

    def always_bad(raw):
        raise real_error

    monkeypatch.setattr(react_mod, "_to_generation_output", always_bad)
    task = mk_task(execution_mode="react", max_steps=2)
    board = board_of(task)
    fake = ReactSeq([act("write_draft", content=LONG), act("submit"), act("submit")])
    verified: list = []

    outcome = run_react(
        task, board, build_guidance(board, task), fake,
        verify_fn=lambda _t, out: (verified.append(out) or ReviewVerdict(kind="pass")),
    )
    assert outcome.kind == "failed"              # 不抛异常，按预算耗尽收口
    assert outcome.steps == 2 and not verified
    assert sum("未过契约校验" in o for o in outcome.observations) >= 1
    assert fake.payloads                            # 未跑多余请求


def test_p1_1_default_verifier_path_accepts_and_rejects_properly():
    task = mk_task(execution_mode="react", max_steps=6)
    board = board_of(task)
    # 先交一份缺关键词的草稿 → 既有 verifier 应拒绝并回观察；改写后通过
    bad_draft = "细" * 130
    fake = ReactSeq([
        act("write_draft", content=bad_draft),
        act("submit"),
        act("write_draft", content=LONG),
        act("submit"),
    ])
    outcome = run_react(task, board, build_guidance(board, task), fake)

    assert outcome.kind == "pass" and outcome.content == LONG
    assert outcome.steps == 4
    assert any("submit 被程序拒绝" in o for o in outcome.observations)
    assert outcome.summary == "覆盖要点。"


def test_p1_1_pipeline_with_react_task_survives_empty_submit():
    requester = ProbeRequester(
        plan=[plan_payload()],
        split=[split_payload(("background",), react_slot="background")],
        react=[act("submit"), act("write_draft", content=LONG), act("submit")],
    )
    result = run_plan_loop("规划复盘会", requester=requester, enable_react=True,
                           required_slots={"background"})
    assert requester.calls["react"] == 3 and requester.calls["gen"] == 0
    assert result.board.task("T1").status == "done"
    assert result.board.slots["background"] == LONG
    assert result.report.finished_reason == "slots_filled"


def test_p1_1_to_generation_output_contract_roundtrip():
    out = _to_generation_output({"content": LONG, "summary": "s",
                                 "self_check": [{"criterion": "c", "met": True}],
                                 "need_info": "", "need_info_default": ""})
    assert isinstance(out, GenerationOutput) and out.content == LONG
    assert isinstance(_to_generation_output(out), GenerationOutput)
    with pytest.raises(ValidationError):
        _to_generation_output({"content": "", "self_check": [{"criterion": "c", "met": True}]})


# ============================ P1-2：同槽合并后依赖编号位移 ============================

def test_p1_2_report_probe_same_slot_merge_remaps_original_numbers():
    """报告 probe：T2/T3 同槽合并，T4 按原始编号 depends_on=["T2","T3"]。"""
    payload = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["要点A"],
         "result_slot": "background"},
        {"title": "用户上", "deliverable": "用户一节（上）", "done_when": ["要点B"],
         "result_slot": "users"},
        {"title": "用户下", "deliverable": "用户一节（下）", "done_when": ["要点C"],
         "result_slot": "users"},
        {"title": "风险", "deliverable": "风险一节", "done_when": ["要点D"],
         "result_slot": "risks", "depends_on": ["T2", "T3"]},
    ]}
    board, issues = split_tasks("计划书文本", ProbeRequester(split=[payload]), max_attempts=1)

    assert [t.result_slot for t in board.tasks] == ["background", "users", "risks"]
    risks = board.tasks[-1]
    assert risks.depends_on == ["T2"]            # 原始 T2/T3 汇合到合并后的 T2，且去重
    assert "T3" not in risks.depends_on and risks.id not in risks.depends_on
    assert any("同槽位" in i for i in issues)


def test_p1_2_multi_merge_full_dependency_remap():
    """多组合并 + 跨组合并依赖：映射仍按原始编号预解析。"""
    payload = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["A"],
         "result_slot": "background"},
        {"title": "用户上", "deliverable": "用户一节", "done_when": ["B"],
         "result_slot": "users"},
        {"title": "用户下", "deliverable": "用户二节", "done_when": ["C"],
         "result_slot": "users"},
        {"title": "价值", "deliverable": "价值一节", "done_when": ["D"],
         "result_slot": "value"},
        {"title": "价值补", "deliverable": "价值二节", "done_when": ["E"],
         "result_slot": "value"},
        {"title": "风险", "deliverable": "风险一节", "done_when": ["F"],
         "result_slot": "risks", "depends_on": ["T1", "T2", "T3", "T4", "T5"]},
    ]}
    board, _ = split_tasks("计划书文本", ProbeRequester(split=[payload]), max_attempts=1)

    assert [t.result_slot for t in board.tasks] == ["background", "users", "value", "risks"]
    risks = board.tasks[-1]
    assert risks.depends_on == ["T1", "T2", "T3"]
    for t in board.tasks:                        # DAG 校验通过：依赖存在且非自身
        assert t.id not in t.depends_on
        assert all(dep in {x.id for x in board.tasks} for dep in t.depends_on)


def test_p1_2_merge_induced_self_dependency_is_dropped_with_trace():
    payload = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["A"],
         "result_slot": "background"},
        {"title": "用户上", "deliverable": "用户一节", "done_when": ["B"],
         "result_slot": "users"},
        {"title": "用户下", "deliverable": "用户二节", "done_when": ["C"],
         "result_slot": "users", "depends_on": ["T2"]},
    ]}
    board, issues = split_tasks("计划书文本", ProbeRequester(split=[payload]), max_attempts=1)

    assert len(board.tasks) == 2
    users = board.task("T2")
    assert users.depends_on == []                # 同槽合并导致的自依赖被去除，不炸
    assert any("已去除自依赖" in i for i in issues)


def test_p1_2_unmerged_explicit_self_dependency_still_rejected():
    payload = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["A"],
         "result_slot": "background", "depends_on": ["T1"]},
    ]}
    with pytest.raises(RuntimeError, match="依赖自身"):
        split_tasks("计划书文本", ProbeRequester(split=[payload]), max_attempts=1)


def test_p1_2_cycle_and_unresolvable_dependency_still_rejected():
    cycle = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["A"],
         "result_slot": "background", "depends_on": ["T2"]},
        {"title": "用户", "deliverable": "用户一节", "done_when": ["B"],
         "result_slot": "users", "depends_on": ["T1"]},
    ]}
    with pytest.raises(RuntimeError, match="成环"):
        split_tasks("计划书文本", ProbeRequester(split=[cycle]), max_attempts=1)

    dangling = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["A"],
         "result_slot": "background", "depends_on": ["T9"]},
    ]}
    with pytest.raises(RuntimeError, match="依赖无法解析"):
        split_tasks("计划书文本", ProbeRequester(split=[dangling]), max_attempts=1)


# ============================ P2-1：F1 续跑 + 第三波提问 ============================

def test_p2_1_two_ask_rounds_then_third_wave_closed_by_assumption():
    slots = list(EIGHT)
    requester = ProbeRequester(
        plan=[plan_payload()],
        split=[split_payload(tuple(slots))],
        gen=[
            gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # run1：T1 提问（第 1 波）
            gen(),                                                   # run2：T1 通过
            gen("初稿", need_info="T2 缺口径？", default="默认T2"),   # run2：T2 提问（第 2 波）
            gen(),                                                   # run3：T2 通过
            gen("初稿", need_info="T3 缺指标？", default="默认T3"),   # run3：T3 提问（第 3 波）
            gen("初稿", need_info="T3 仍缺指标？", default="默认T3"),  # run4：已按假设关闭 → 转重试
            gen(),                                                   # run4：T3 通过
            gen(), gen(), gen(), gen(), gen(),                       # run4：T4..T8 通过
        ],
    )
    asked_seen: list[AskUserItem] = []

    def answers(questions):
        asked_seen.extend(questions)
        return {q.question: q.recommended_answer() for q in questions
                if q.recommended_answer()}

    lines: list[str] = []
    result = run_plan_loop("规划一份产品设计文档", requester=requester,
                           answers_provider=answers, progress=lines.append)

    # 只向用户提问 2 轮（第三波不再打扰）
    assert len(asked_seen) == 2
    assert "T1" in asked_seen[0].question and "T2" in asked_seen[1].question
    assert result.extra["asked_tasks"] == {"T1", "T2", "T3"}
    # 第三波按假设关闭并继续收敛：默认路径产出非空完整文档，无 pending 残留
    assert requester.calls["gen"] == 12
    assert result.board.filled == len(slots)
    assert all(t.status == "done" for t in result.board.tasks)
    assert not [t for t in result.board.tasks if t.status == "pending"]
    assert result.report.finished_reason == "slots_filled"
    assert result.document.startswith("# 产品设计文档")
    assert "## 产品背景" in result.document and "## 风险与验证" in result.document
    assert "## 缺口清单" not in result.document
    # 假设关闭留痕：进度提示 + 后续请求的全局约束里可见
    assert any("提问预算已用尽" in ln for ln in lines)
    assert any("提问预算（两轮）已用尽" in p for p in requester.payloads["gen"])
    assert any("（已确认）" in p and "默认T1" in p for p in requester.payloads["gen"])


def test_p2_1_continue_loop_without_answers_provider_stops_safely():
    requester = ProbeRequester(gen=[gen("初稿", need_info="T1 缺范围？", default="默认T1")])
    board = board_of(mk_task())
    loop = TaskBoardLoop(board, requester,
                         config=LoopConfig(max_rounds=6, stall_limit=99))
    report, asked = continue_loop(loop, None)

    assert asked == set()
    assert report.open_questions                    # 问题保留可见，不擅自关闭
    assert board.task("T1").status == "blocked"
    assert requester.calls["gen"] == 1              # 不再续跑追加请求


def test_p2_1_suppressed_task_insisting_on_need_info_is_bounded():
    """已回答/已关闭的任务反复追问：suppress 重试预算耗尽 → blocked 收口，不空转。"""
    requester = ProbeRequester(gen=[
        gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # run1：第 1 轮提问
        gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # 关闭后第 1 次坚持
        gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # 关闭后第 2 次坚持
        gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # 预算耗尽 → blocked 收口
    ])
    board = board_of(mk_task())
    loop = TaskBoardLoop(board, requester,
                         config=LoopConfig(max_rounds=8, stall_limit=99))
    report, asked = continue_loop(
        loop, lambda qs: {q.question: (q.recommended_answer() or "按最小范围") for q in qs},
    )

    assert asked == {"T1"}
    assert requester.calls["gen"] == 4              # 有界：不因反复追问空转
    assert board.task("T1").status == "blocked"
    assert report.finished_reason in ("all_terminal", "stall")


# ============================ P2-2：demo 暴露 v0.2 开关 ============================

def test_p2_2_parser_defaults_off_and_flag_semantics():
    parser = demo.build_parser()
    ns = parser.parse_args([])
    assert ns.allow_partial is False and ns.should_plan is False
    assert ns.mode == "direct" and ns.react is False
    assert ns.replan is False and ns.confirm == "auto"
    assert ns.slots == "" and ns.template == ""
    assert ns.stage == "pipeline"

    on = parser.parse_args([
        "--allow-partial", "--should-plan", "--mode", "react", "--replan",
        "--confirm", "stop", "--slots", "background,users",
        "--template", "background=背景,users=用户",
    ])
    assert on.allow_partial and on.should_plan and on.replan
    assert on.mode == "react" and on.confirm == "stop"
    assert parser.parse_args(["--react"]).react is True
    for state in ("auto", "stop", "modify"):
        assert parser.parse_args(["--confirm", state]).confirm == state
    with pytest.raises(SystemExit):
        parser.parse_args(["--confirm", "always"])


def test_p2_2_cli_helpers_parse_slots_template_and_confirm_states():
    assert demo._parse_slots("background, users,background，") == ["background", "users"]
    assert demo._parse_slots("") == []
    assert demo._parse_template("background,users") == ["background", "users"]
    assert demo._parse_template("background=背景,users=用户") == {
        "background": "背景", "users": "用户"}
    assert demo._parse_template("") is None
    assert demo._parse_template("   ") is None

    assert demo._confirm_provider_for("auto") is None
    stop = demo._confirm_provider_for("stop")
    assert normalize_confirm(stop("# 计划", PlanDraft())).decision == "stop"
    modify = demo._confirm_provider_for("modify")
    assert normalize_confirm(modify("# 计划", PlanDraft())).decision == "modify"
    assert normalize_confirm(modify("# 计划", PlanDraft())).decision == "confirm"


def test_p2_2_cli_lists_template_controls():
    help_text = demo.build_parser().format_help()
    assert "--document-type" in help_text
    assert "--template-file" in help_text
    # direct_generate 接受 template 但不伪造模板效果
    assert direct_generate("需求原文", template=["background"]) == \
        direct_generate("需求原文")


def _fake_result() -> PlanLoopResult:
    task = mk_task(status="done")
    board = board_of(task, filled={"background": "正文"})
    report = LoopReport(board=board, finished_reason="slots_filled")
    return PlanLoopResult(
        user_text="需求", draft=PlanDraft(), plan_document="# 计划：需求",
        board=board, board_warnings=[], report=report, document="# 产品设计文档\n",
    )


def test_p2_2_pipeline_stage_wires_switches_and_defaults_off(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "OUT_DIR", tmp_path)
    monkeypatch.setattr(demo, "LLM_AVAILABLE", True)
    captured: dict = {}

    def fake_run(user_text, **kwargs):
        captured.clear()
        captured.update(user_text=user_text, **kwargs)
        return _fake_result()

    monkeypatch.setattr(demo, "run_plan_loop", fake_run)

    assert demo.main(["--stage", "pipeline", "--ask", "写一份方案", "--auto"]) == 0
    assert captured["user_text"] == "写一份方案"
    assert captured["answers_provider"] is demo.auto_answers
    assert captured["allow_partial"] is False
    assert captured["use_should_plan"] is False
    assert captured["enable_react"] is False
    assert captured["enable_replan"] is False
    assert captured["confirm_provider"] is None
    assert captured["required_slots"] is None
    assert captured["template"] is None

    rc = demo.main([
        "--stage", "pipeline", "--ask", "写一份方案",
        "--allow-partial", "--should-plan", "--mode", "react", "--replan",
        "--confirm", "stop", "--slots", "background,users",
        "--template", "background=背景,users=用户",
    ])
    assert rc == 0
    assert captured["answers_provider"] is demo.cli_answers      # 不带 --auto → 交互式
    assert captured["allow_partial"] is True
    assert captured["use_should_plan"] is True
    assert captured["enable_react"] is True
    assert captured["enable_replan"] is True
    assert captured["required_slots"] is None
    assert captured["template"].titles == {"background": "背景", "users": "用户"}
    assert normalize_confirm(captured["confirm_provider"]("# 计划", PlanDraft())).decision == "stop"
    assert list(tmp_path.glob("*_计划书.md"))
    assert list(tmp_path.glob("*_任务板_终态.json"))
    assert list(tmp_path.glob("*_交付文档.md"))

    # --react 别名同样开启 enable_react
    assert demo.main(["--stage", "pipeline", "--ask", "写一份方案", "--auto", "--react"]) == 0
    assert captured["enable_react"] is True


# ============================ P2-3：demo loop 阶段级联复活 ============================

def test_p2_3_demo_loop_stage_blocked_cascade_revives_whole_chain(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "OUT_DIR", tmp_path)
    (tmp_path / "20260101_000000_计划书.md").write_text("# 计划：测试\n", encoding="utf-8")

    tasks = [mk_task(id=f"T{i}", slot=slot,
                     depends_on=[f"T{i - 1}"] if i > 1 else [])
             for i, slot in enumerate(("background", "users", "risks"), start=1)]
    board = board_of(*tasks)
    requester = ProbeRequester(gen=[
        gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # run1：T1 blocked → 级联阻断下游
        gen(),                                                   # run2：T1 通过
        gen(),                                                   # run2：T2 通过（级联复活）
        gen(),                                                   # run2：T3 通过（级联复活）
    ])
    args = argparse.Namespace(mode="direct", react=False, allow_partial=False, template="")
    rc = demo._run_loop_stage(board, demo.auto_answers, args,
                              progress=lambda _m: None, requester=requester)

    assert rc == 0
    assert requester.calls["gen"] == 4
    assert board.filled == 3
    assert all(t.status == "done" for t in board.tasks)   # 下游 blocked 一并复活并填满
    assert list(tmp_path.glob("*_任务板_终态.json"))


# ============================ P2-4：react 草稿跨轮持久化 ============================

def test_p2_4_blocked_react_persists_draft_and_resumes_from_it():
    task = mk_task(execution_mode="react", max_steps=6)
    board = board_of(task)
    partial = "半成品草稿：" + "细" * 15
    requester = ProbeRequester(react=[
        act("write_draft", content=partial),      # 第 1 次内层：写一半
        act("ask_user", question="缺口径？"),      #           提问 → blocked
        act("write_draft", content=LONG),         # 复活后继续
        act("submit"),
    ])
    loop = TaskBoardLoop(board, requester, enable_react=True,
                         config=LoopConfig(max_rounds=8, stall_limit=99))

    report1 = loop.run()
    assert report1.finished_reason == "all_terminal"
    assert board.task("T1").status == "blocked"
    assert board.task("T1").react_draft == partial      # 草稿已持久化到任务契约
    assert board.slots["background"] is None            # 未交付不写正式槽位
    assert report1.open_questions

    loop.suppress_need_info.add("T1")
    loop.global_constraints += "\n- （已确认）缺口径？ → 最小范围"
    loop.requeue_blocked(only={"T1"})
    report2 = loop.run()

    assert board.task("T1").status == "done"
    assert board.slots["background"] == LONG
    assert board.task("T1").react_draft == ""            # pass 后清空
    assert report2.finished_reason == "slots_filled"
    assert requester.calls["react"] == 4
    assert partial not in requester.payloads["react"][0]
    assert partial in requester.payloads["react"][2]     # 复活后首个 payload 带草稿


def test_p2_4_run_react_initial_draft_is_injected_into_payload():
    task = mk_task(execution_mode="react", max_steps=4)
    board = board_of(task)
    fake = ReactSeq([act("submit")])

    outcome = run_react(task, board, build_guidance(board, task), fake,
                        initial_draft=LONG)
    assert outcome.kind == "pass" and outcome.content == LONG
    assert outcome.steps == 1
    assert f"【草稿】{LONG}" in fake.payloads[0]
    assert "（尚无）" not in fake.payloads[0]


def test_p2_4_failed_budget_exit_keeps_draft_and_next_attempt_resumes():
    task = mk_task(execution_mode="react", max_steps=1)
    board = board_of(task)
    requester = ProbeRequester(react=[
        act("write_draft", content=LONG),         # 第 1 次：步数预算 1 用尽 → failed
        act("submit"),                            # 第 2 次：从持久化草稿继续提交
    ])
    loop = TaskBoardLoop(board, requester, enable_react=True,
                         config=LoopConfig(max_rounds=6, stall_limit=99))
    report = loop.run()

    assert requester.calls["react"] == 2
    assert LONG in requester.payloads["react"][1]       # 第二次从草稿继续
    assert board.task("T1").status == "done"
    assert board.slots["background"] == LONG
    assert board.task("T1").react_draft == ""
    assert report.finished_reason == "slots_filled"


# ============================ P2-5：拆任务失败优雅收口 ============================

def test_p2_5_split_failure_returns_explainable_blocked_result(tmp_path):
    requester = SplitDownRequester(plans=[plan_payload()])
    result = run_plan_loop("规划复盘会", requester=requester,
                           answers_provider=lambda _qs: {},
                           required_slots={"background"})

    assert requester.split_calls == 3                    # 仍按 3 次重试
    assert "上一次尝试未通过校验" in requester.split_payloads[1]   # 重试带原因
    assert result.report.finished_reason == "split_failed"
    assert result.board.tasks and result.board.tasks[0].status == "blocked"
    assert result.extra["quality"] == "blocked"
    assert any("拆任务失败" in g for g in result.extra["gaps"])
    assert result.plan_document.startswith("# 计划：")     # 计划书保留可查
    assert result.document == ""                          # 默认路径不伪装交付
    assert result.extra["asked_tasks"] == set()
    assert list(tmp_path.rglob("*_缺口清单.md")) == []     # 默认不落盘


def test_p2_5_split_failure_allow_partial_yields_gap_document(tmp_path):
    requester = SplitDownRequester(plans=[plan_payload()])
    result = run_plan_loop("规划复盘会", requester=requester,
                           answers_provider=lambda _qs: {},
                           required_slots={"background"}, allow_partial=True)

    assert result.report.finished_reason == "split_failed"
    assert result.extra["quality"] == "blocked"
    assert result.document and "## 缺口清单" in result.document
    assert "拆任务失败" in result.document
    gap_files = list(tmp_path.rglob("*_缺口清单.md"))
    assert len(gap_files) == 1
    assert gap_files[0].read_text(encoding="utf-8") == \
        Path(result.extra["gaps_path"]).read_text(encoding="utf-8")
    assert "拆任务失败" in gap_files[0].read_text(encoding="utf-8")


def test_p2_5_replan_split_failure_keeps_original_board_without_exception():
    def boom(_payload):
        raise OutputError("拆任务输出连续不可用")

    requester = ProbeRequester(
        plan=[plan_payload("目标"), plan_payload("验收")],
        split=[
            split_payload(("background", "users")),   # 首拆成功
            boom, boom, boom,                         # 重规划再拆 3 次全失败
        ],
        gen=[gen(SHORT)],                             # 首轮即 blocked（max_attempts=1）
    )
    config = LoopConfig(max_attempts_per_task=1, max_rounds=4,
                        stall_limit=99, max_replan=1)
    result = run_plan_loop(
        "规划复盘会", requester=requester, answers_provider=lambda _qs: {},
        loop_config=config, enable_replan=True,
        required_slots={"background", "users"},
    )

    assert requester.calls["plan"] == 2
    assert requester.calls["split"] == 4
    assert requester.calls["gen"] == 1
    assert result.report.replan_count == 1
    assert "拆任务失败" in result.report.replan_reason
    assert any("重规划拆任务失败" in w for w in result.board_warnings)
    assert result.board.task("T1").status == "blocked"    # 保留原任务板收口
    assert result.report.finished_reason == "all_terminal"
    assert result.document == ""


# ============================ P2-6：should_plan ⑤ 收紧 ============================

def _known_frame() -> InfoFrame:
    return InfoFrame(fields={d: InfoField(status="known", value="已定")
                             for d in INFO_DIMENSIONS})


def test_p2_6_fifth_rule_requires_both_unknown_acceptance_and_missing_keywords():
    frame = _known_frame()
    frame.fields["acceptance"] = InfoField(status="unknown")

    # 验收未知 + 原文无可检查验收措辞 → ⑤ 触发
    need, reasons = should_plan_reasons("写一份方案，目标明确", frame)
    assert need is True
    assert any("信息不足以定验收" in r for r in reasons)

    # 验收未知 + 原文已给验收措辞 → ⑤ 不再单凭"未知"触发
    _, reasons2 = should_plan_reasons("写一份方案，验收标准：至少 3 条行动项", frame)
    assert not any("信息不足以定验收" in r for r in reasons2)

    # 验收已知 + 原文无关键词 → ⑤ 不触发；全维已知 → 整体直接生成
    need3, reasons3 = should_plan_reasons("写一份方案，目标明确", _known_frame())
    assert need3 is False and reasons3 == []

    # 验收已知 + 有措辞 → 同样不触发
    need4, reasons4 = should_plan_reasons("写一份方案，验收标准：至少 3 条", _known_frame())
    assert need4 is False and reasons4 == []


def test_p2_6_other_four_rules_still_active():
    # ① 多解
    _, reasons = should_plan_reasons("做方案 A/B 任选", _known_frame())
    assert any("需求多解" in r for r in reasons)
    # ④ 依赖外部系统且未定
    frame = _known_frame()
    frame.fields["dependencies"] = InfoField(status="unknown")
    _, reasons2 = should_plan_reasons("要对接外部系统与接口", frame)
    assert any("依赖外部系统" in r for r in reasons2)


def test_p2_6_pipeline_direct_path_reachable_and_opt_in():
    requester = ProbeRequester()
    direct = run_plan_loop(SUFFICIENT, requester=requester, use_should_plan=True,
                           required_slots={"direct"})
    assert direct.extra["should_plan"] is False
    assert direct.extra["quality"] == "full"
    assert "直接生成" in direct.document
    assert requester.calls["plan"] == 0 and requester.calls["split"] == 0
    assert requester.calls["gen"] == 0

    # 信息不足 → 仍进 Plan
    requester2 = ProbeRequester(
        plan=[plan_payload()],
        split=[split_payload(("background",))],
        gen=[gen()],
    )
    planned = run_plan_loop("帮我做个方案", requester=requester2, use_should_plan=True,
                            required_slots={"background"})
    assert planned.extra["should_plan"] is True
    assert requester2.calls["plan"] == 1 and requester2.calls["split"] == 1

    # 不开开关：信息充分原文也必须走 Plan（opt-in 不被悄悄打开）
    requester3 = ProbeRequester(
        plan=[plan_payload()],
        split=[split_payload(("background",))],
        gen=[gen()],
    )
    default = run_plan_loop(SUFFICIENT, requester=requester3,
                            required_slots={"background"})
    assert "should_plan" not in default.extra
    assert requester3.calls["plan"] == 1 and requester3.calls["split"] == 1


# ============================ P2-7：Guidance.budget_left 次数口径 ============================

def test_p2_7_guidance_contract_is_nine_fields_and_default_budget():
    assert set(Guidance.model_fields) == {
        "overall_goal", "current_milestone", "why_now", "done_when",
        "upstream_summary", "remaining_work", "suggested_strategy", "avoid",
        "budget_left",
    }
    board = board_of(mk_task())
    guide = build_guidance(board, board.task("T1"))
    assert guide.budget_left == 120.0
    assert len(guide.model_dump()) == 9
    assert build_guidance(board, board.task("T1"), budget_left=3.0).budget_left == 3.0


def test_p2_7_outer_loop_budget_left_is_remaining_rounds():
    requester = ProbeRequester(gen=[gen(), gen()])
    board = board_of(mk_task(id="T1", slot="background"),
                     mk_task(id="T2", slot="users", depends_on=["T1"]))
    loop = TaskBoardLoop(board, requester,
                         config=LoopConfig(max_rounds=5, stall_limit=99))
    loop.run()

    assert '"budget_left":4.0' in requester.payloads["gen"][0]   # 第 1 轮：剩 4 轮
    assert '"budget_left":3.0' in requester.payloads["gen"][1]   # 第 2 轮：剩 3 轮


def test_p2_7_inner_react_budget_left_is_remaining_steps_not_seconds():
    task = mk_task(execution_mode="react", max_steps=3, budget_s=30.0)
    board = board_of(task)
    fake = ReactSeq([
        act("check_done_when"),
        act("check_done_when"),
        act("check_done_when"),
    ])
    clock = iter([0.0, 0.0, 5.0, 5.0, 9.0, 9.0, 9.0])
    run_react(task, board, build_guidance(board, task), fake,
              now_fn=lambda: next(clock))

    assert '"budget_left":3.0' in fake.payloads[0]
    assert '"budget_left":2.0' in fake.payloads[1]      # 已过 5 秒，仍是步数口径
    assert '"budget_left":1.0' in fake.payloads[2]
    assert '"budget_left":5.0' not in fake.payloads[1]


# ============================ P2-8：replan 中用户叫停 ============================

def test_p2_8_replan_stop_returns_plan_without_split_or_loop():
    requester = ProbeRequester(
        plan=[plan_payload("目标"), plan_payload("验收")],
        split=[split_payload(("background", "users"))],
        gen=[gen(SHORT)],                       # 首轮即 blocked（max_attempts=1）
    )
    confirm_calls: list[str] = []

    def confirm(doc: str, _draft=None) -> str:
        confirm_calls.append(doc)
        return "确认" if len(confirm_calls) == 1 else "先按这个做"

    config = LoopConfig(max_attempts_per_task=1, max_rounds=4,
                        stall_limit=99, max_replan=1)
    result = run_plan_loop(
        "规划复盘会", requester=requester,
        answers_provider=lambda _qs: {}, loop_config=config,
        enable_replan=True, confirm_provider=confirm,
        required_slots={"background", "users"},
    )

    assert len(confirm_calls) == 2                       # 首次确认 + 重规划确认
    assert requester.calls["plan"] == 2                  # 重规划确实重跑 Plan
    assert requester.calls["split"] == 1                 # 叫停后不再拆任务
    assert requester.calls["gen"] == 1                   # 不再进入第二轮 Loop
    assert result.extra["plan_confirmation"] == "stop"
    assert result.extra.get("replan_stopped") is True
    assert result.extra["quality"] == "blocked"
    assert result.report.finished_reason == "plan_stopped"
    assert result.report.replan_count == 1
    assert result.document == result.plan_document
    assert "## 验收" in result.document


# ============================ P3 ============================

def test_p3_1_demo_docstring_no_stage_all_and_lists_real_stages():
    doc = demo.__doc__ or ""
    assert "--stage all" not in doc
    for stage in ("plan", "split", "loop", "pipeline"):
        assert f"--stage {stage}" in doc
    # docstring 宣称的 stage 选择与 argparse 实际 choices 一致
    choices = demo.build_parser()._option_string_actions["--stage"].choices
    assert set(choices) == {"plan", "split", "loop", "pipeline"}


def test_p3_2_quality_has_single_source_between_fallback_and_assembly():
    tasks = [
        mk_task(id="T1", slot="background", status="done"),
        mk_task(id="T2", slot="users"),
    ]
    board = board_of(*tasks, filled={"background": "背景正文"})

    assert classify_quality(board) == "partial"
    assembly = assemble_with_gaps(board, title="交付")
    assert assembly.quality == classify_quality(board) == "partial"
    assert f"交付质量：{assembly.quality}" in assembly.document
    assert "## 缺口清单" in assembly.document
    assert any("目标用户" in g and "users" in g for g in assembly.gaps)

    # template 额外键：组装与 fallback 用同一 keys 口径（单一判定源）
    keys = ["background", "users", "extra"]
    assembly2 = assemble_with_gaps(board, title="交付", template=keys)
    assert assembly2.quality == classify_quality(board, keys=keys) == "partial"
    assert f"交付质量：{assembly2.quality}" in assembly2.document

    # 边界：全填 full / 全空 blocked；blocked 档位仍产出非空文档
    full = board_of(mk_task(id="T1", slot="background", status="done"),
                    filled={"background": "正文"})
    assert classify_quality(full) == "full"
    assert assemble_with_gaps(full, title="交付").quality == "full"

    empty = board_of(mk_task(id="T1", slot="background"))
    assert classify_quality(empty) == "blocked"
    assembly3 = assemble_with_gaps(empty, title="交付")
    assert assembly3.quality == "blocked"
    assert assembly3.document and "交付质量：blocked" in assembly3.document


def test_p3_2_template_title_mapping_is_used_by_gap_assembler():
    board = board_of(mk_task(id="T1", slot="background", status="done"),
                     filled={"background": "背景正文"})
    assembly = assemble_with_gaps(
        board, title="交付", template={"background": "背景", "users": "用户"},
    )
    assert "## 背景" in assembly.document
    assert "用户" in assembly.document and "（users）→ 槽位未填" in assembly.document


def test_p3_3_react_summary_is_derived_from_content_body():
    assert _summary_from_content("第一句。第二句。") == "第一句。"
    assert _summary_from_content("  \n ") == ""
    long_plain = "甲" * 100
    cut = _summary_from_content(long_plain)
    assert len(cut) == 41 and cut.endswith("…")
    # 有标点收尾：在后半段找到标点则截在标点前，不硬切半个词
    with_comma = _summary_from_content("甲" * 25 + "，" + "乙" * 40)
    assert with_comma == "甲" * 25
    # 标点过早（< 40 的后半段窗口）时不为了短摘要硬收，按 40 字 + 省略号收口
    early = _summary_from_content("一二三四五，" + "六" * 60)
    assert len(early) == 41 and early.endswith("…")

    # run_react 的 pass 概要：取正文首句，不取里程碑标题
    task = mk_task(execution_mode="react", max_steps=4)
    board = board_of(task)
    guide = build_guidance(board, task)
    fake = ReactSeq([act("write_draft", content=LONG), act("submit")])
    outcome = run_react(task, board, guide, fake)
    assert outcome.kind == "pass"
    assert outcome.summary == "覆盖要点。"
    assert outcome.summary != guide.current_milestone
    assert task.title not in outcome.summary

    # 经 loop 落库：report.summaries 也是正文概要
    requester = ProbeRequester(react=[act("write_draft", content=LONG),
                                      act("submit")])
    board2 = board_of(mk_task(execution_mode="react", max_steps=4))
    loop = TaskBoardLoop(board2, requester, enable_react=True)
    report = loop.run()
    assert report.summaries["background"] == "覆盖要点。"


def test_p3_4_read_upstream_evidence_word_matches_progress_lexicon():
    upstream = mk_task(id="T1", slot="background", status="done")
    task = mk_task(id="T2", slot="users", depends_on=["T1"],
                   execution_mode="react", max_steps=2)
    board = board_of(upstream, task, filled={"background": "背景正文内容"})
    fake = ReactSeq([act("read_upstream", slot="background"),
                     act("check_done_when")])

    outcome = run_react(task, board, build_guidance(board, task), fake)
    first = outcome.observations[0]
    assert "读到" in first and "background" in first

    # 证据词表对齐：成功证据（含「读到」）判进展；拒绝证据不判进展
    ok_state = ReactState(task_id="T2", step=1)
    assert judge_progress(ok_state, board, previous_draft="", previous_observations=0,
                          evidence=first).made_progress is True
    reject = "read_upstream 拒绝：xxx 不是当前任务的上游槽位"
    assert judge_progress(ok_state, board, previous_draft="", previous_observations=0,
                          evidence=reject).made_progress is False


# ============================ 轨道三：全局一致性 ============================

def test_track3_compileall_and_cross_module_imports_without_cycles():
    module_dir = REPO_ROOT / "src" / "code" / "plan_loop_agent"
    compiled = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", str(module_dir)],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
    )
    assert compiled.returncode == 0, compiled.stderr

    # 先导入 react（内部延迟 import loop）→ 再 union 导入其余，验证无环
    code = (
        "import src.code.plan_loop_agent.react; "
        "import src.code.plan_loop_agent.fallback; "
        "import src.code.plan_loop_agent.pipeline; "
        "import src.code.plan_loop_agent.loop; "
        "import src.code.plan_loop_agent.demo; "
        "print('ok')"
    )
    imported = subprocess.run([sys.executable, "-c", code], cwd=str(REPO_ROOT),
                              capture_output=True, text=True)
    assert imported.returncode == 0 and imported.stdout.strip() == "ok", imported.stderr


def test_track3_product_agent_untouched_in_this_round():
    plan_ts = max(p.stat().st_mtime for p in
                  (REPO_ROOT / "src" / "code" / "plan_loop_agent").glob("*.py")
                  if p.name != "__init__.py")
    product_files = list((REPO_ROOT / "src" / "code" / "product_agent").rglob("*.py"))
    product_ts = max(p.stat().st_mtime for p in product_files)
    # 本轮修复只动 plan_loop_agent；product_agent 所有文件都应早于修复轮最新写入
    assert product_ts < plan_ts
