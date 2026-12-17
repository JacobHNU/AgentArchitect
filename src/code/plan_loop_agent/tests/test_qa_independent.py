"""QA 独立验证（严过关 / Yan）——不依赖工程师的 test_v02_features.py。

针对 F1–F8 自行设计的额外边界 / 失败路径用例，重点是 F6「retryable 改按
外层轮次计数」在多次 retryable 下会不会提前触顶 max_rounds 导致槽位填不满。

本文件只新增测试，不改业务源码、不改 v0.1 基线与 v0.2 工程师测试。
"""

from __future__ import annotations

from pathlib import Path

from src.code.plan_loop_agent import contracts as contracts_mod
from src.code.plan_loop_agent import loop as loop_mod
from src.code.plan_loop_agent import task_board as task_board_mod
from src.code.plan_loop_agent.contracts import LoopConfig, PlanDraft, Task, TaskBoard
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop, verify
from src.code.plan_loop_agent.pipeline import assemble_board_document, run_plan_loop
from src.code.plan_loop_agent.plan_mode import PLAN_SECTIONS, PlanModeSession, render_plan_document
from src.code.plan_loop_agent.requester import OutputError

LONG = "正文。" + "细" * 130          # > 120，正常 pass
SHORT = "短"                           # < 120，触发 retryable


def gen(content: str = LONG, *, need_info: str = "", default: str = "") -> dict:
    return {
        "content": content,
        "summary": "一句话概要",
        "self_check": [{"criterion": "c", "met": True, "note": "n"}],
        "need_info": need_info,
        "need_info_default": default,
    }


def plan_done() -> dict:
    return {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {"目标": "复盘会"}},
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


class QaStageRequester:
    """按 instruct 分发的全链路伪请求器；plan_calls 可注入 OutputError。"""

    def __init__(self, *, plan: list[dict], split: dict, gen_outputs: list[dict],
                 plan_errors: int = 0) -> None:
        self.plan = list(plan)
        self.split = split
        self.gen_outputs = list(gen_outputs)
        self.plan_errors = plan_errors
        self.plan_calls = 0
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs):
        payload = kwargs.get("payload", "")
        self.payloads.append(payload)
        instruct = kwargs.get("instruct", "")
        if "自检" in instruct:
            if not self.gen_outputs:
                raise AssertionError("生成罐头用尽（疑似多跑了一轮 loop）")
            return kwargs["out_model"].model_validate(self.gen_outputs.pop(0))
        if "翻译" in instruct:
            return kwargs["out_model"].model_validate(self.split)
        self.plan_calls += 1
        if self.plan_calls <= self.plan_errors:
            raise OutputError("QA 注入：计划输出连续不可用")
        return kwargs["out_model"].model_validate(self.plan.pop(0))


class QaLoopFake:
    def __init__(self, outputs: list[dict]) -> None:
        self.outputs = list(outputs)
        self.payloads: list[str] = []
        self.progress = None

    def request(self, **kwargs) -> GenerationOutput:
        self.payloads.append(kwargs["payload"])
        return GenerationOutput.model_validate(self.outputs.pop(0))


def chained_board(slots: tuple[str, ...]) -> TaskBoard:
    tasks, deps = [], []
    for i, s in enumerate(slots, start=1):
        tasks.append(Task(id=f"T{i}", title=s, deliverable=f"{s} 一节",
                          done_when=["含要点"], result_slot=s, depends_on=list(deps)))
        deps = [f"T{i}"]
    board = TaskBoard(tasks=tasks)
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)
    return board


# ============ F1：两轮提问（含级联 blocked）后必须续跑到收敛 ============

def test_qa_f1_two_ask_rounds_with_cascade_converge():
    slots = ("background", "users", "scenarios", "value")
    requester = QaStageRequester(
        plan=[plan_done()], split=split_payload(slots),
        gen_outputs=[
            gen(),                                                   # run1: T1 pass
            gen("初稿", need_info="T2 缺范围？", default="默认T2"),    # run1: T2 blocked（级联 T3/T4）
            gen(),                                                   # run2: T2 pass
            gen("初稿", need_info="T3 缺口径？", default="默认T3"),    # run2: T3 blocked（级联 T4）
            gen(),                                                   # run3: T3 pass
            gen(),                                                   # run3: T4 pass → 收敛
        ],
    )
    seen = []

    def answers(questions):
        seen.extend(questions)
        return {q.question: q.recommended_answer() for q in questions if q.recommended_answer()}

    result = run_plan_loop("QA 续跑", requester=requester, answers_provider=answers,
                           required_slots=set(slots))

    assert result.board.filled == 4, f"两轮回答后应填满 4 槽，实际 {result.board.progress()}"
    assert [t.status for t in result.board.tasks] == ["done"] * 4
    assert result.report.finished_reason == "slots_filled"
    assert len(seen) == 2, f"应按任务号去重恰好问两轮，实际 {len(seen)}"
    assert [q.recommended_answer() for q in seen] == ["默认T2", "默认T3"]
    assert result.extra["asked_tasks"] == {"T2", "T3"}


# ============ F3：Plan 连续 OutputError → pipeline 不抛、收口、run 结束 ============

def test_qa_f3_pipeline_survives_plan_output_error():
    slots = ("background", "users")
    requester = QaStageRequester(
        plan=[], split=split_payload(slots),
        gen_outputs=[gen(), gen()], plan_errors=2,     # 首两轮 Plan 请求必失败
    )
    # 不应抛 RuntimeError
    result = run_plan_loop("QA 兜底", requester=requester,
                           answers_provider=lambda qs: {}, required_slots=set(slots))

    assert requester.plan_calls == 2
    assert result.extra["plan_completed"] is True
    assert result.extra["assumptions"], "兜底应留下按假设收口记录"
    assert result.report.finished_reason == "slots_filled"
    assert result.board.filled == 2


# ============ F4：第二轮 payload 含已答项与假设项 ============

def test_qa_f4_reinjection_contains_exact_answer_and_assumption():
    requester = QaStageRequester(plan=[plan_ask(), plan_done()], split={}, gen_outputs=[])

    def answers(questions):
        return {questions[0].question: "QA  answered: 用影响矩阵"}

    session = PlanModeSession("QA 回注", requester, max_rounds=2)
    session.run(answers)

    assert len(requester.payloads) >= 2
    second = requester.payloads[1]
    assert "QA  answered: 用影响矩阵" in second, "已答内容须原样回注"
    assert "已澄清" in second and "已按假设收口" in second
    assert "负责人何时确认？" in second, "跳过项须作为假设回注"
    assert "不要再问" in second


# ============ F5：空 draft 也渲染全部标题，不报错 ============

def test_qa_f5_empty_draft_still_renders_all_sections():
    md = render_plan_document(PlanDraft(), title="QA 空计划")
    for title in PLAN_SECTIONS:
        assert f"## {title}" in md
    assert md.startswith("# 计划：QA 空计划")


# ============ F2：默认 allow_partial=False 不落缺口文件、返回空串 ============

def test_qa_f2_default_keeps_v01_empty_document_and_no_gap_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    slots = ("background", "users", "scenarios", "value")
    requester = QaStageRequester(
        plan=[plan_done()], split=split_payload(slots),
        gen_outputs=[
            gen(), gen(),
            gen("初稿", need_info="上线范围未定？", default="最小范围"),
        ],
    )
    result = run_plan_loop("QA 默认", requester=requester,
                           answers_provider=None, required_slots=set(slots))

    assert result.document == "", "默认路径非 8 槽应保持 v0.1 的空串逻辑"
    assert assemble_board_document(result.board, title="t") == ""
    assert list(tmp_path.rglob("*_缺口清单.md")) == [], "默认路径不得写缺口清单文件"

    # 同一场景 opt-in：非空文档 + quality + 缺口文件
    sub = tmp_path / "partial"
    sub.mkdir()
    monkeypatch.chdir(sub)
    requester2 = QaStageRequester(
        plan=[plan_done()], split=split_payload(slots),
        gen_outputs=[gen(), gen(),
                     gen("初稿", need_info="上线范围未定？", default="最小范围")],
    )
    partial = run_plan_loop("QA 部分", requester=requester2,
                            answers_provider=None, required_slots=set(slots),
                            allow_partial=True)
    assert partial.document and "## 缺口清单" in partial.document
    assert partial.extra["quality"] in ("partial", "blocked")
    assert any("上线范围" in g for g in partial.extra["gaps"])
    gap_path = Path(partial.extra["gaps_path"])
    assert gap_path.exists() and gap_path.name.endswith("_缺口清单.md")
    assert "上线范围" in gap_path.read_text(encoding="utf-8")
    gaps = list((sub / "outputs" / "plan_loop_agent").glob("*_缺口清单.md"))
    assert len(gaps) == 1, f"缺口清单应落盘到 outputs/plan_loop_agent/，实际 {gaps}"


# ============ F6 核心风险：多次 retryable 后应能填满（默认配置） ============

def test_qa_f6_many_retries_still_fill_under_default_config():
    # 真实 8 槽（与 product_agent 契约的 SECTION_KEYS 一致）
    slots = ("background", "users", "value", "scenarios",
             "interaction", "features", "implementation", "risks")
    # 每个任务先短后长：8 个任务 × (retryable + pass) = 16 个外层轮次
    outputs = []
    for _ in slots:
        outputs += [gen(SHORT), gen()]
    fake = QaLoopFake(outputs)
    loop = TaskBoardLoop(chained_board(slots), fake)   # 全部默认配置：max_rounds=24

    report = loop.run()

    assert report.finished_reason == "slots_filled", (
        f"默认配置下 8 任务各重试一次（16 轮）应填满，实际 {report.finished_reason} "
        f"{report.board.progress()}"
    )
    assert report.board.filled == 8
    assert all(t.status == "done" and t.attempts == 1 for t in report.board.tasks)
    retry_logs = [log for log in report.logs if log.verdict == "retryable"]
    assert len(retry_logs) == 8
    assert all("running→pending(attempts=1)" in log.state_transition for log in retry_logs)
    # 每轮 retryable 的反馈都要注入到下一次 payload
    assert sum(1 for p in fake.payloads if "正文过短" in p) == 8


# ============ F6 风险定界：retryable 次数逼近 max_rounds 时的预算行为 ============

def test_qa_f6_retry_heavier_than_budget_stops_at_budget_with_gaps():
    slots = ("background", "users", "value", "scenarios",
             "interaction", "features", "implementation", "risks")
    # 每任务需 2 次 retryable + 第 3 次 pass（max_attempts_per_task=3）
    outputs = []
    for _ in slots:
        outputs += [gen(SHORT), gen(SHORT), gen()]
    fake = QaLoopFake(outputs)
    loop = TaskBoardLoop(
        chained_board(slots), fake,
        config=LoopConfig(max_attempts_per_task=3, max_rounds=12, stall_limit=99),
    )
    report = loop.run()

    # 预算是硬上限（设计稿 §停止条件）：12 轮只够 4 个任务走完 3 次尝试
    assert report.finished_reason == "budget"
    assert report.board.filled == 4, f"预算触顶时已填 {report.board.filled} 槽"
    assert any(t.status == "pending" for t in report.board.tasks)


# ============ F6：retryable 反馈逐轮回填（两次重试） ============

def test_qa_f6_feedback_carried_through_two_retries():
    fake = QaLoopFake([gen(SHORT), gen(SHORT), gen()])
    loop = TaskBoardLoop(
        chained_board(("background",)), fake,
        config=LoopConfig(max_attempts_per_task=3, max_rounds=6, stall_limit=99),
    )
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    assert report.board.task("T1").attempts == 2
    assert len([p for p in fake.payloads if "正文过短" in p]) == 2
    assert all("running→pending" in log.state_transition
               for log in report.logs if log.verdict == "retryable")


# ============ F8：常量源统一 + 数值保持基线 ============

def test_qa_f8_shared_policy_keeps_baseline_numbers_and_boundary():
    assert loop_mod.LENGTH_POLICY is contracts_mod.LENGTH_POLICY
    assert task_board_mod.LENGTH_POLICY is contracts_mod.LENGTH_POLICY
    assert (contracts_mod.LENGTH_POLICY.min_content,
            contracts_mod.LENGTH_POLICY.deliverable_max) == (120, 200)

    task = Task(id="T1", title="t", deliverable="d", done_when=["x"], result_slot="s")
    below = GenerationOutput(content="正" * 119, self_check=[{"criterion": "c", "met": True}])
    edge = GenerationOutput(content="正" * 120, self_check=[{"criterion": "c", "met": True}])
    assert verify(task, below).kind == "retryable"
    assert verify(task, edge).kind == "pass"


# ============ 轨道三：跨模块 import ============

def test_qa_cross_module_imports():
    import importlib
    for mod in ("contracts", "requester", "plan_mode", "task_board", "loop", "pipeline", "demo"):
        importlib.import_module(f"src.code.plan_loop_agent.{mod}")
