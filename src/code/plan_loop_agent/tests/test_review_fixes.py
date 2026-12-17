"""第 13 课评审修复回归测试（P1-1/P1-2 + P2 全部 + P3 可测项）。

对应报告《第13课-P1新增内容-CodeReview与测试报告》（2026-12-15 21:56）：
- P1：react 空草稿 submit、同槽合并依赖位移；
- P2：续跑不再封顶 3 次 + F1 专项、demo v0.2 开关、demo 复活级联、
  react 草稿持久化、拆任务失败优雅收口、should_plan ⑤ 收紧、
  Guidance.budget_left 语义统一、replan 中用户叫停；
- P3：demo docstring、质量档位单一判定源、react 概要取正文、证据词表对齐。

全部离线、零凭据：伪 requester/provider 注入，不碰网络。
不改既有基线测试文件（新增回归只放本文件）。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.code.plan_loop_agent import demo
from src.code.plan_loop_agent.contracts import (
    INFO_DIMENSIONS,
    InfoField,
    InfoFrame,
    LoopConfig,
    LoopReport,
    PlanDraft,
    ReactState,
    Task,
    TaskBoard,
)
from src.code.plan_loop_agent.fallback import classify_quality
from src.code.plan_loop_agent.guidance import build_guidance, judge_progress
from src.code.plan_loop_agent.loop import TaskBoardLoop
from src.code.plan_loop_agent.pipeline import (
    PlanLoopResult,
    assemble_with_gaps,
    continue_loop,
    run_plan_loop,
)
from src.code.plan_loop_agent.plan_mode import should_plan_reasons
from src.code.plan_loop_agent.react import _summary_from_content, run_react
from src.code.plan_loop_agent.requester import OutputError
from src.code.plan_loop_agent.task_board import split_tasks
from src.code.product_agent.contracts import SECTION_KEYS

LONG = "覆盖要点。" + "细" * 130     # > 120，可通过长度与自检
SHORT = "短"


# ---------------------------- 罐头 / 伪请求器 ----------------------------

def gen(content: str = LONG, *, need_info: str = "", default: str = "") -> dict:
    return {
        "content": content,
        "summary": "一句话概要",
        "self_check": [{"criterion": "覆盖要点", "met": True, "note": "n"}],
        "need_info": need_info,
        "need_info_default": default,
    }


def plan_done(topic: str = "目标") -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {topic: "可交付"}},
        ],
        "is_plan_completed": True,
        "ask_user": [],
    }


def split_payload(slots: tuple[str, ...], *, react_slot: str | None = None) -> dict:
    tasks, deps = [], []
    for i, slot in enumerate(slots, start=1):
        task = {
            "title": f"写作{slot}一节",
            "deliverable": f"{slot} 一节（200–300 字）",
            "done_when": ["覆盖要点"],
            "result_slot": slot,
            "depends_on": list(deps),
        }
        if react_slot and slot == react_slot:
            task.update({"execution_mode": "react", "max_steps": 6})
        tasks.append(task)
        deps = [f"T{i}"]
    return {"tasks": tasks}


class StageFake:
    """按 instruct 分发 Plan / Split / Loop / ReAct 的离线伪请求器。"""

    def __init__(self, *, plan=(), split=(), gen_outputs=(), react_outputs=()) -> None:
        self.plan = list(plan)
        self.split = list(split)
        self.gen_outputs = list(gen_outputs)
        self.react_outputs = list(react_outputs)
        self.plan_calls = self.split_calls = self.gen_calls = self.react_calls = 0
        self.payloads: list[str] = []
        self.react_payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs):
        instruct = kwargs.get("instruct", "")
        payload = kwargs.get("payload", "")
        self.payloads.append(payload)
        if "5 个 action" in instruct:
            self.react_payloads.append(payload)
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


class SeqFake:
    """按序吐出 ReActProposal，并记录每次 payload。"""

    def __init__(self, items) -> None:
        self.items = list(items)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs):
        self.payloads.append(kwargs.get("payload", ""))
        if not self.items:
            raise AssertionError("ReAct 罐头用尽（疑似多跑一步）")
        item = self.items.pop(0)
        if isinstance(item, dict):
            return kwargs["out_model"].model_validate(item)
        return item


class SplitFake:
    """拆任务罐头：始终返回同一份 tasks。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.progress = None

    def request(self, **kwargs):
        return kwargs["out_model"].model_validate(self.payload)


class SplitFailStageFake:
    """Plan 正常、拆任务连续 OutputError（触发 split_tasks RuntimeError）。"""

    def __init__(self) -> None:
        self.progress = None
        self.plan_calls = 0
        self.split_calls = 0

    def request(self, **kwargs):
        if "翻译" in kwargs.get("instruct", ""):
            self.split_calls += 1
            raise OutputError("罐头：拆任务输出连续不可用")
        self.plan_calls += 1
        return kwargs["out_model"].model_validate(plan_done())


def single_task_board(slot: str = "background", **task_kwargs) -> TaskBoard:
    base = dict(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot=slot)
    base.update(task_kwargs)
    task = Task(**base)
    board = TaskBoard(tasks=[task])
    board.slots[slot] = None
    return board


# ============================ P1-1：react 空草稿 submit ============================

def test_p1_1_empty_draft_submit_is_observed_and_never_enters_verifier():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=6)
    board = single_task_board()
    fake = SeqFake([
        {"thought": "先提", "action": "submit", "args": {}},
        {"thought": "写草稿", "action": "write_draft", "args": {"content": LONG}},
        {"thought": "提交", "action": "submit", "args": {}},
    ])
    verified = []
    from src.code.plan_loop_agent.contracts import ReviewVerdict

    outcome = run_react(
        task, board, build_guidance(board, task), fake,
        verify_fn=lambda t, o: (verified.append(o) or ReviewVerdict(kind="pass")),
    )

    assert outcome.kind == "pass" and outcome.content == LONG
    assert any("草稿为空" in o for o in outcome.observations)
    assert len(verified) == 1            # 空草稿 submit 不进入 verifier
    assert outcome.steps == 3            # 空提交仍消耗一步


def test_p1_1_submit_normalization_error_is_contained_as_observation(monkeypatch):
    """契约归一抛 ValidationError 时也只记观察、消耗一步，不炸穿。"""
    import src.code.plan_loop_agent.react as react_mod
    from src.code.plan_loop_agent.loop import GenerationOutput

    try:
        GenerationOutput(content="", self_check=[{"criterion": "c", "met": True}])
    except ValidationError as exc:          # 真实契约错误，避免手造异常结构
        real_error = exc
    else:                                    # pragma: no cover
        raise AssertionError("GenerationOutput 应拒绝空 content")

    calls = {"n": 0}
    real = react_mod._to_generation_output

    def flaky(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            raise real_error
        return real(payload)

    monkeypatch.setattr(react_mod, "_to_generation_output", flaky)

    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=6)
    board = single_task_board()
    fake = SeqFake([
        {"thought": "写", "action": "write_draft", "args": {"content": LONG}},
        {"thought": "提1", "action": "submit", "args": {}},
        {"thought": "补写", "action": "write_draft", "args": {"content": LONG + "补"}},
        {"thought": "提2", "action": "submit", "args": {}},
    ])
    outcome = run_react(task, board, build_guidance(board, task), fake)

    assert outcome.kind == "pass"
    assert any("未过契约校验" in o for o in outcome.observations)
    assert outcome.steps == 4


def test_p1_1_pipeline_react_empty_submit_does_not_crash():
    requester = StageFake(
        plan=[plan_done()],
        split=[split_payload(("background",), react_slot="background")],
        gen_outputs=[],
        react_outputs=[
            {"thought": "先提", "action": "submit", "args": {}},
            {"thought": "写草稿", "action": "write_draft", "args": {"content": LONG}},
            {"thought": "提交", "action": "submit", "args": {}},
        ],
    )
    result = run_plan_loop("规划复盘会", requester=requester, enable_react=True,
                           required_slots={"background"})
    assert result.board.task("T1").status == "done"
    assert result.board.slots["background"] == LONG
    assert requester.react_calls == 3


# ============================ P1-2：同槽合并依赖位移 ============================

def test_p1_2_same_slot_merge_remaps_original_dependency_numbers():
    """报告 probe：T2/T3 同槽合并后，T4 按原始编号写的 depends_on=["T2","T3"] 不再自依赖。"""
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
    board, issues = split_tasks("计划书", SplitFake(payload), max_attempts=1)

    assert [t.id for t in board.tasks] == ["T1", "T2", "T3"]
    assert [t.result_slot for t in board.tasks] == ["background", "users", "risks"]
    risks = board.task("T3")
    assert risks.depends_on == ["T2"]        # 原始 T2/T3 都映射到合并后的 T2，且去重
    assert "T3" not in risks.depends_on      # 不再依赖自身
    assert any("同槽位" in i for i in issues)


def test_p1_2_merge_induced_self_dependency_dropped_with_note():
    payload = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["要点A"],
         "result_slot": "background"},
        {"title": "用户上", "deliverable": "用户一节（上）", "done_when": ["要点B"],
         "result_slot": "users", "depends_on": ["T3"]},
        {"title": "用户下", "deliverable": "用户一节（下）", "done_when": ["要点C"],
         "result_slot": "users"},
    ]}
    board, issues = split_tasks("计划书", SplitFake(payload), max_attempts=1)
    assert len(board.tasks) == 2
    users = board.task("T2")
    assert users.depends_on == []            # T3 与自身同槽合并 → 自依赖已去除
    assert any("已去除自依赖" in i for i in issues)


def test_p1_2_explicit_self_dependency_still_rejected():
    payload = {"tasks": [
        {"title": "背景", "deliverable": "背景一节", "done_when": ["要点A"],
         "result_slot": "background", "depends_on": ["T1"]},
    ]}
    with pytest.raises(RuntimeError, match="依赖自身"):
        split_tasks("计划书", SplitFake(payload), max_attempts=1)


# ============================ P2-1：F1 续跑 + 第三波提问 ============================

def test_p2_1_f1_third_wave_question_auto_closed_and_converges_to_full_doc(
    monkeypatch, tmp_path
):
    """两轮提问后第三波新问题不再打扰用户：按假设关闭并继续跑到收敛（默认路径非空文档）。"""
    monkeypatch.chdir(tmp_path)
    slots = list(SECTION_KEYS)
    requester = StageFake(
        plan=[plan_done()],
        split=[split_payload(tuple(slots))],
        gen_outputs=[
            gen(),                                                    # run1: T1 pass
            gen("初稿", need_info="T2 缺范围？", default="默认T2"),     # run1: T2 blocked（级联）
            gen(),                                                    # run2: T2 pass
            gen(),                                                    # run2: T3 pass
            gen("初稿", need_info="T4 缺口径？", default="默认T4"),     # run2: T4 blocked（级联）
            gen(),                                                    # run3: T4 pass
            gen(),                                                    # run3: T5 pass
            gen("初稿", need_info="T6 缺指标？", default="默认T6"),     # run3: T6 blocked（第三波）
            gen("初稿", need_info="T6 仍缺指标？", default="默认T6"),   # run4: 已关闭 → 转重试
            gen(),                                                    # run4: T6 pass
            gen(),                                                    # run4: T7 pass
            gen(),                                                    # run4: T8 pass
        ],
    )
    seen = []

    def answers(questions):
        seen.extend(questions)
        return {q.question: q.recommended_answer()
                for q in questions if q.recommended_answer()}

    lines: list[str] = []
    result = run_plan_loop(
        "规划一份产品设计文档", requester=requester, answers_provider=answers,
        required_slots=set(slots), progress=lines.append,
    )

    assert len(seen) == 2                       # 仍只向用户提问两轮（不增加提问轮数）
    assert result.extra["asked_tasks"] == {"T2", "T4", "T6"}
    assert result.board.filled == len(slots)
    assert all(t.status == "done" for t in result.board.tasks)
    assert result.report.finished_reason == "slots_filled"
    assert result.document and result.document.startswith("# ")   # 默认路径不再空文档
    assert "## 产品背景" in result.document
    assert any("提问预算已用尽" in ln for ln in lines)
    # 第三波问题按假设关闭并写入全局约束（后续 payload 可见）
    assert any("提问预算（两轮）已用尽" in p for p in requester.payloads)


def test_p2_1_continue_loop_returns_report_and_asked_tasks():
    """共享编排函数：demo/pipeline 同口径，返回 (report, asked_tasks)。"""
    fake = StageFake(
        plan=[], split=[],
        gen_outputs=[
            gen("初稿", need_info="T1 缺范围？", default="默认T1"),
            gen(),
        ],
    )
    board = single_task_board()
    loop = TaskBoardLoop(board, fake, config=LoopConfig(max_rounds=6, stall_limit=99))
    report, asked = continue_loop(loop, lambda qs: {q.question: "按最小范围" for q in qs})
    assert report.finished_reason == "slots_filled"
    assert asked == {"T1"}
    assert board.task("T1").status == "done"


# ============================ P2-2：demo 暴露 v0.2 开关 ============================

def test_p2_2_demo_parser_defaults_off_and_switches_parse():
    parser = demo.build_parser()
    defaults = parser.parse_args([])
    assert defaults.allow_partial is False
    assert defaults.should_plan is False
    assert defaults.mode == "direct" and defaults.react is False
    assert defaults.replan is False
    assert defaults.confirm == "auto"
    assert defaults.slots == "" and defaults.template == ""

    on = parser.parse_args([
        "--allow-partial", "--should-plan", "--mode", "react", "--replan",
        "--confirm", "stop", "--slots", "background,users",
        "--template", "background=背景,users=用户",
    ])
    assert on.allow_partial and on.should_plan and on.mode == "react" and on.replan
    assert on.confirm == "stop"
    assert demo._parse_slots(on.slots) == ["background", "users"]
    assert demo._parse_template(on.template) == {"background": "背景", "users": "用户"}
    assert demo._parse_template("background,users") == ["background", "users"]
    assert demo._parse_template("") is None

    # confirm 三态映射
    assert demo._confirm_provider_for("auto") is None
    stop_provider = demo._confirm_provider_for("stop")
    assert stop_provider("# 计划", PlanDraft()) == "先按这个做"
    modify_provider = demo._confirm_provider_for("modify")
    assert "修改" in modify_provider("# 计划", PlanDraft())
    assert modify_provider("# 计划", PlanDraft()) == "确认"


def _fake_direct_result(user_text: str) -> PlanLoopResult:
    board = TaskBoard(
        tasks=[Task(id="D1", title="直接生成", deliverable="d", done_when=["非空"],
                    result_slot="direct", status="done")],
        slots={"direct": "正文"},
    )
    return PlanLoopResult(
        user_text=user_text, draft=PlanDraft(), plan_document="# 计划：x",
        board=board, board_warnings=[],
        report=LoopReport(board=board, finished_reason="direct"), document="",
    )


def test_p2_2_demo_pipeline_wires_switches_into_run_plan_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "OUT_DIR", tmp_path)
    monkeypatch.setattr(demo, "LLM_AVAILABLE", True)
    captured: dict = {}

    def fake_run(user_text, **kwargs):
        captured["user_text"] = user_text
        captured.update(kwargs)
        return _fake_direct_result(user_text)

    monkeypatch.setattr(demo, "run_plan_loop", fake_run)

    rc = demo.main([
        "--stage", "pipeline", "--ask", "写一份方案", "--auto",
        "--allow-partial", "--should-plan", "--react", "--replan",
        "--confirm", "stop", "--slots", "background,users",
        "--template", "background,users",
    ])
    assert rc == 0
    assert captured["allow_partial"] is True
    assert captured["use_should_plan"] is True
    assert captured["enable_react"] is True
    assert captured["enable_replan"] is True
    assert captured["required_slots"] is None
    assert captured["template"].keys == ("background", "users")
    assert captured["confirm_provider"]("# 计划", PlanDraft()) == "先按这个做"

    # 不传开关时：默认全关 = v0.1 行为
    captured.clear()
    rc2 = demo.main(["--stage", "pipeline", "--ask", "写一份方案", "--auto"])
    assert rc2 == 0
    assert captured["allow_partial"] is False
    assert captured["use_should_plan"] is False
    assert captured["enable_react"] is False
    assert captured["enable_replan"] is False
    assert captured["confirm_provider"] is None
    assert captured["required_slots"] is None
    assert captured["template"] is None


# ============================ P2-3：demo 复活走级联 ============================

def test_p2_3_demo_loop_stage_revives_blocked_with_cascade(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "OUT_DIR", tmp_path)
    (tmp_path / "20260101_000000_计划书.md").write_text("# 计划：测试\n", encoding="utf-8")

    tasks, deps = [], []
    for i, slot in enumerate(("background", "users", "risks"), start=1):
        tasks.append(Task(id=f"T{i}", title=slot, deliverable=f"{slot} 一节",
                          done_when=["覆盖要点"], result_slot=slot,
                          depends_on=list(deps)))
        deps = [f"T{i}"]
    board = TaskBoard(tasks=tasks)
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)

    fake = StageFake(
        plan=[], split=[],
        gen_outputs=[
            gen("初稿", need_info="T1 缺范围？", default="默认T1"),   # T1 blocked → 级联 T2/T3
            gen(),                                                   # T1 pass（复活后）
            gen(),                                                   # T2 pass（级联复活）
            gen(),                                                   # T3 pass（级联复活）
        ],
    )
    args = argparse.Namespace(mode="direct", react=False, allow_partial=False, template="")
    rc = demo._run_loop_stage(board, demo.auto_answers, args,
                              progress=lambda _m: None, requester=fake)

    assert rc == 0
    assert board.filled == 3
    assert all(t.status == "done" for t in board.tasks)
    assert list(tmp_path.glob("*_任务板_终态.json"))


# ============================ P2-4：react blocked 草稿持久化 ============================

def test_p2_4_react_blocked_keeps_draft_and_resumes_from_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=6)
    board = TaskBoard(tasks=[task])
    board.slots["background"] = None
    partial_draft = "半成品草稿：" + "细" * 20

    fake = StageFake(
        plan=[], split=[], gen_outputs=[],
        react_outputs=[
            {"thought": "写一半", "action": "write_draft", "args": {"content": partial_draft}},
            {"thought": "问口径", "action": "ask_user", "args": {"question": "缺口径？"}},
            {"thought": "补全", "action": "write_draft", "args": {"content": LONG}},
            {"thought": "提交", "action": "submit", "args": {}},
        ],
    )
    loop = TaskBoardLoop(board, fake, enable_react=True,
                         config=LoopConfig(max_rounds=8, stall_limit=99))
    report1 = loop.run()

    assert board.task("T1").status == "blocked"
    assert board.task("T1").react_draft == partial_draft     # blocked 时草稿已持久化
    assert report1.open_questions

    # 用户回答 → suppress + 复活 → 再次执行必须从上次草稿继续
    loop.suppress_need_info.add("T1")
    loop.global_constraints += "\n- （已确认）缺口径？ → 按最小范围"
    loop.requeue_blocked(only={"T1"})
    report2 = loop.run()

    assert board.task("T1").status == "done"
    assert board.slots["background"] == LONG
    assert board.task("T1").react_draft == ""                # 交付后清空持久化草稿
    assert report2.finished_reason == "slots_filled"
    assert len(fake.react_payloads) == 4
    assert partial_draft not in fake.react_payloads[0]
    assert partial_draft in fake.react_payloads[2]           # 复活后的第一请求带回草稿


# ============================ P2-5：拆任务失败优雅收口 ============================

def test_p2_5_split_failure_returns_blocked_result_not_exception(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requester = SplitFailStageFake()
    result = run_plan_loop("规划复盘会", requester=requester,
                           answers_provider=lambda qs: {}, required_slots={"background"})

    assert requester.split_calls == 3                        # 拆任务 3 次尝试后失败
    assert result.report.finished_reason == "split_failed"
    assert result.board.tasks and result.board.tasks[0].status == "blocked"
    assert result.extra["quality"] == "blocked"
    assert any("拆任务失败" in g for g in result.extra["gaps"])
    assert result.plan_document.startswith("# 计划：")
    assert result.document == ""                             # 默认路径仍空文档，但可解释
    assert list(tmp_path.rglob("*_缺口清单.md")) == []


def test_p2_5_split_failure_with_allow_partial_yields_gap_document(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requester = SplitFailStageFake()
    result = run_plan_loop("规划复盘会", requester=requester,
                           answers_provider=lambda qs: {}, required_slots={"background"},
                           allow_partial=True)

    assert result.document and "## 缺口清单" in result.document
    assert "拆任务失败" in result.document
    assert result.extra["quality"] == "blocked"
    gap_path = Path(result.extra["gaps_path"])
    assert gap_path.exists() and "拆任务失败" in gap_path.read_text(encoding="utf-8")


# ============================ P2-6：should_plan ⑤ 收紧 ============================

def _all_known_frame() -> InfoFrame:
    return InfoFrame(fields={d: InfoField(status="known", value="v") for d in INFO_DIMENSIONS})


def test_p2_6_should_plan_fifth_rule_needs_unknown_acceptance_and_no_keywords():
    # 验收措辞已在原文里：即使框架里 acceptance 未知，⑤ 也不再单凭「未知」触发
    frame = _all_known_frame()
    frame.fields["acceptance"] = InfoField(status="unknown")
    _, reasons = should_plan_reasons("写一份方案，验收标准：至少 3 条行动项", frame)
    assert not any("信息不足以定验收" in r for r in reasons)

    # 验收未知 + 原文无可检查验收措辞 → ⑤ 触发
    _, reasons2 = should_plan_reasons("写一份方案，目标明确", frame)
    assert any("信息不足以定验收" in r for r in reasons2)

    # 信息充分（验收已知且措辞可检查、其它维度已知）→ 不进 Plan
    need3, reasons3 = should_plan_reasons("写一份方案，验收标准：至少 3 条行动项",
                                          _all_known_frame())
    assert need3 is False and reasons3 == []


def test_p2_6_pipeline_should_plan_sufficient_direct_insufficient_plan():
    sufficient = (
        "写一份 300-500 字复盘会方案，目标明确，包含背景与用户，技术栈不限，"
        "交付物为文档，验收标准：至少 3 条行动项，不依赖外部系统。"
    )
    requester = StageFake(plan=[], split=[], gen_outputs=[])
    direct = run_plan_loop(sufficient, requester=requester, use_should_plan=True,
                           required_slots={"direct"})
    assert direct.extra["should_plan"] is False
    assert "直接生成" in direct.document
    assert requester.plan_calls == 0 and requester.split_calls == 0

    requester2 = StageFake(plan=[plan_done()], split=[split_payload(("background",))],
                           gen_outputs=[gen()])
    planned = run_plan_loop("帮我做一个方案", requester=requester2, use_should_plan=True,
                            required_slots={"background"})
    assert planned.extra["should_plan"] is True
    assert requester2.plan_calls == 1 and requester2.split_calls == 1


# ============================ P2-7：Guidance.budget_left 语义统一 ============================

def test_p2_7_react_budget_left_counts_remaining_steps():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=2)
    board = single_task_board()
    fake = SeqFake([
        {"thought": "查缺口", "action": "check_done_when", "args": {}},
        {"thought": "再查", "action": "check_done_when", "args": {}},
    ])
    run_react(task, board, build_guidance(board, task), fake, now_fn=lambda: 0.0)

    assert '"budget_left":2.0' in fake.payloads[0]    # 剩余步数（不是秒数）
    assert '"budget_left":1.0' in fake.payloads[1]


# ============================ P2-8：replan 中用户叫停 ============================

def test_p2_8_replan_stop_skips_split_and_loop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requester = StageFake(
        plan=[plan_done("目标"), plan_done("验收")],
        split=[split_payload(("background", "users"))],
        gen_outputs=[gen(SHORT)],                        # T1 短稿 → blocked（max_attempts=1）
    )
    calls: list[str] = []

    def confirm(doc: str) -> str:
        calls.append(doc)
        return "确认" if len(calls) == 1 else "先按这个做"

    config = LoopConfig(max_attempts_per_task=1, max_rounds=4,
                        stall_limit=99, max_replan=1)
    result = run_plan_loop("规划复盘会", requester=requester,
                           answers_provider=lambda qs: {}, loop_config=config,
                           enable_replan=True, confirm_provider=confirm,
                           required_slots={"background", "users"})

    assert len(calls) == 2                           # 首次确认 + 重规划确认
    assert requester.plan_calls == 2                 # 重规划确实重跑了 Plan
    assert requester.split_calls == 1                # 叫停后不再拆任务
    assert requester.gen_calls == 1                  # 不再跑第二轮 Loop
    assert result.extra["plan_confirmation"] == "stop"
    assert result.extra.get("replan_stopped") is True
    assert result.extra["quality"] == "blocked"
    assert result.report.finished_reason == "plan_stopped"
    assert result.report.replan_count == 1
    assert result.document == result.plan_document
    assert "## 验收" in result.document


# ============================ P3 ============================

def test_p3_1_demo_docstring_lists_real_stage_names():
    doc = demo.__doc__ or ""
    assert "--stage all" not in doc
    assert "--stage pipeline" in doc
    for stage in ("plan", "split", "loop", "pipeline"):
        assert f"--stage {stage}" in doc


def test_p3_2_quality_single_source_between_classify_and_assemble():
    board = TaskBoard(tasks=[
        Task(id="T1", title="背景", deliverable="背景一节", done_when=["覆盖要点"],
             result_slot="background", status="done"),
        Task(id="T2", title="用户", deliverable="用户一节", done_when=["覆盖要点"],
             result_slot="users"),
    ])
    board.slots.update({"background": "正文", "users": None})
    assert classify_quality(board) == "partial"

    assembly = assemble_with_gaps(board, title="T",
                                  template=["background", "users", "extra"])
    # template 多出的键计入缺口：assemble_with_gaps 与 classify_quality(keys=...) 同源
    assert assembly.quality == classify_quality(
        board, keys=["background", "users", "extra"])
    assert assembly.quality == "partial"
    assert f"交付质量：{assembly.quality}" in assembly.document


def test_p3_2_pipeline_document_header_matches_extra_quality(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requester = StageFake(
        plan=[plan_done()], split=[split_payload(("background", "users"))],
        gen_outputs=[gen(), gen("初稿", need_info="缺范围？", default="默认")],
    )
    result = run_plan_loop("规划复盘会", requester=requester, answers_provider=None,
                           required_slots={"background", "users"},
                           allow_partial=True, enable_react=True)
    assert result.extra["quality"] == "partial"
    assert f"交付质量：{result.extra['quality']}" in result.document


def test_p3_3_react_pass_summary_comes_from_content_not_milestone():
    task = Task(id="T1", title="写背景", deliverable="背景一节",
                done_when=["覆盖要点"], result_slot="background",
                execution_mode="react", max_steps=4)
    board = single_task_board()
    guide = build_guidance(board, task)
    fake = SeqFake([
        {"thought": "写", "action": "write_draft", "args": {"content": LONG}},
        {"thought": "提", "action": "submit", "args": {}},
    ])
    outcome = run_react(task, board, guide, fake)

    assert outcome.kind == "pass"
    assert outcome.summary and outcome.summary != guide.current_milestone
    assert outcome.summary == "覆盖要点。"            # 正文首句，而非 "T1 写背景"

    # 概要派生规则：首句优先、过长截断加省略号、空串安全
    assert _summary_from_content("第一句。" + "后续" * 40) == "第一句。"
    assert _summary_from_content("") == ""
    truncated = _summary_from_content("甲" * 100)
    assert truncated.endswith("…") and len(truncated) == 41


def test_p3_4_read_upstream_evidence_matches_progress_word_list():
    upstream = Task(id="T1", title="背景", deliverable="背景一节",
                    done_when=["覆盖要点"], result_slot="background", status="done")
    task = Task(id="T2", title="用户", deliverable="用户一节",
                done_when=["覆盖要点"], result_slot="users",
                depends_on=["T1"], execution_mode="react", max_steps=2)
    board = TaskBoard(tasks=[upstream, task])
    board.slots.update({"background": "背景正文内容", "users": None})

    fake = SeqFake([
        {"thought": "读上游", "action": "read_upstream", "args": {"slot": "background"}},
        {"thought": "查完", "action": "check_done_when", "args": {}},
    ])
    outcome = run_react(task, board, build_guidance(board, task), fake)

    first_obs = outcome.observations[0]
    assert "读到" in first_obs and "background" in first_obs
    state = ReactState(task_id="T2", step=1, draft="", observations=["占位"])
    log = judge_progress(state, board, previous_draft="", previous_observations=1,
                         evidence=first_obs)
    assert log.made_progress is True                  # 证据词表（含「读到」）与文案对齐
