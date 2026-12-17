"""P1 增量测试（D9/D10/D11）：Loop 自适应、兜底与 pipeline 串接。"""

from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    LoopConfig,
    LoopReport,
    ReviewVerdict,
    Task,
    TaskBoard,
)
from src.code.plan_loop_agent.fallback import (
    classify_quality,
    finished,
    grade_verdict,
    revise_board,
    should_replan,
)
from src.code.plan_loop_agent.loop import GenerationOutput, TaskBoardLoop, verify
from src.code.plan_loop_agent.pipeline import run_plan_loop

LONG = "覆盖要点。" + "细" * 130
SHORT = "短"


def gen(content: str = LONG, *, need_info: str = "", default: str = "") -> dict:
    return {
        "content": content, "summary": "一句话概要",
        "self_check": [{"criterion": "覆盖要点", "met": True, "note": "n"}],
        "need_info": need_info, "need_info_default": default,
    }


def plan_done(topic: str = "目标") -> dict:
    return {"edit_plan_draft_ops": [
        {"action": "add", "target_id": "goal", "content": {topic: "可交付"}}],
        "is_plan_completed": True, "ask_user": []}


def split_payload(slots: tuple[str, ...]) -> dict:
    tasks, deps = [], []
    for i, slot in enumerate(slots, start=1):
        tasks.append({
            "title": f"写作{slot}一节", "deliverable": f"{slot} 一节（200–300 字）",
            "done_when": ["覆盖要点"], "result_slot": slot, "depends_on": list(deps),
        })
        deps = [f"T{i}"]
    return {"tasks": tasks}


class LoopFake:
    def __init__(self, outputs: list[dict]) -> None:
        self.outputs = list(outputs)
        self.progress = None

    def request(self, **kwargs) -> GenerationOutput:
        return GenerationOutput.model_validate(self.outputs.pop(0))


class StageFake:
    """按 instruct 分发的全链路伪请求器。"""

    def __init__(self, *, plan: list[dict], split: list[dict],
                 gen_outputs: list[dict]) -> None:
        self.plan = list(plan)
        self.split = list(split)
        self.gen_outputs = list(gen_outputs)
        self.plan_calls = 0
        self.split_calls = 0
        self.gen_calls = 0
        self.progress = None

    def request(self, **kwargs):
        instruct = kwargs.get("instruct", "")
        if "自检" in instruct:
            self.gen_calls += 1
            data = self.gen_outputs.pop(0)
        elif "翻译" in instruct:
            self.split_calls += 1
            data = self.split.pop(0)
        else:
            self.plan_calls += 1
            data = self.plan.pop(0)
        return kwargs["out_model"].model_validate(data)


def base_board() -> TaskBoard:
    board = TaskBoard(tasks=[
        Task(id="T1", title="背景", deliverable="背景一节", done_when=["覆盖要点"],
             result_slot="background"),
        Task(id="T2", title="用户", deliverable="用户一节", done_when=["覆盖要点"],
             result_slot="users", depends_on=["T1"]),
        Task(id="T3", title="风险", deliverable="风险一节", done_when=["覆盖要点"],
             result_slot="risks"),
    ])
    board.slots.update({"background": None, "users": None, "risks": None})
    return board


# ---------- D9/N5：select 跳过 blocked 依赖 ----------

def test_d9_select_skips_blocked_dependency_and_continues_independent_task():
    board = base_board()
    board.task("T1").status = "blocked"
    loop = TaskBoardLoop(board, LoopFake([gen()]),
                         config=LoopConfig(max_rounds=4, stall_limit=99))
    assert loop.select().id == "T3"
    report = loop.run()
    assert report.board.task("T3").status == "done"
    assert report.board.task("T2").status == "blocked"
    assert report.board.slots["risks"]


def test_d9_invalidate_downstream_triggered_on_upstream_rerun():
    board = base_board()
    board.task("T1").status = "pending"
    board.task("T2").status = "done"
    board.slots["background"] = "旧背景"
    board.slots["users"] = "旧用户"
    loop = TaskBoardLoop(board, LoopFake([gen()]),
                         config=LoopConfig(max_rounds=1, stall_limit=99))
    report = loop.run()
    assert report.board.slots["background"] == LONG
    assert report.board.slots["users"] is None      # 下游失效
    assert report.board.task("T2").status == "pending"
    assert report.finished_reason == "budget"


# ---------- D10/N4/N6：分级验收 + replan ----------

def test_d10_graded_acceptance_and_quality():
    task = Task(id="T1", title="t", deliverable="d", done_when=["基本覆盖"],
                result_slot="s", minimum_done_when=["及格线"],
                target_done_when=["理想线"])
    output = GenerationOutput(
        content=LONG,
        self_check=[{"criterion": "及格线", "met": False},
                    {"criterion": "基本覆盖", "met": True}],
    )
    assert grade_verdict(task, output, ReviewVerdict(kind="pass")).kind == "retryable"

    good = GenerationOutput(
        content=LONG,
        self_check=[{"criterion": "及格线", "met": True},
                    {"criterion": "基本覆盖", "met": True}],
    )
    verdict = grade_verdict(task, good, ReviewVerdict(kind="pass"))
    assert verdict.kind == "pass" and "理想线" in verdict.feedback

    board = base_board()
    board.slots = {"background": LONG, "users": None, "risks": None}
    assert classify_quality(board) == "partial"
    assert finished(board) == (False, "")


def test_d10_should_replan_two_paths_and_revise_board():
    board = base_board()
    for t in board.tasks:
        t.status = "blocked"
    need, path, reason = should_replan(board, None, max_replan=1)
    assert need and path == "plan_to_plan" and "blocked" in reason
    assert should_replan(board, None, max_replan=0)[0] is False

    report = LoopReport(board=board, violations=["T1 边界违规：声称已上线"])
    need, path, _ = should_replan(board, report, max_replan=1)
    assert need and path == "replan_board"

    board.slots["background"] = "旧"
    revised = revise_board(board, "fatal 回退")
    assert all(t.status == "pending" for t in revised.tasks)
    assert revised.slots["background"] is None
    assert any("正文只写方案" in t.done_when[0] for t in revised.tasks)


# ---------- D11/opt-in：should_plan 直接生成 ----------

SUFFICIENT = (
    "写一份 300-500 字复盘会方案，目标明确，包含背景与用户，技术栈不限，"
    "交付物为文档，验收标准：至少 3 条行动项，不依赖外部系统。"
)


def test_d11_should_plan_direct_path_skips_plan_and_split():
    requester = StageFake(plan=[], split=[], gen_outputs=[])
    result = run_plan_loop(SUFFICIENT, requester=requester,
                           use_should_plan=True, required_slots={"direct"})
    assert result.extra["should_plan"] is False
    assert "直接生成" in result.document
    assert requester.plan_calls == 0 and requester.split_calls == 0


def test_d11_confirm_gate_stop_prevents_splitting():
    requester = StageFake(plan=[plan_done()], split=[], gen_outputs=[])
    result = run_plan_loop(
        "规划复盘会", requester=requester,
        confirm_provider=lambda doc: "先按这个做", allow_partial=True,
    )
    assert result.extra["plan_confirmation"] == "stop"
    assert "## 目标" in result.document
    assert requester.plan_calls == 1 and requester.split_calls == 0
    assert requester.gen_calls == 0


def test_d11_replan_after_all_blocked_then_fills_board():
    requester = StageFake(
        plan=[plan_done("目标"), plan_done("验收")],
        split=[split_payload(("background", "users")),
               split_payload(("background", "users"))],
        gen_outputs=[gen(SHORT), gen(SHORT), gen(), gen()],
    )
    config = LoopConfig(max_attempts_per_task=2, max_rounds=2,
                        stall_limit=99, max_replan=1)
    result = run_plan_loop(
        "规划复盘会", requester=requester, answers_provider=lambda qs: {},
        loop_config=config, enable_replan=True, allow_partial=True,
        required_slots={"background", "users"},
    )
    assert requester.plan_calls == 2
    assert requester.split_calls == 2
    assert result.report.replan_count == 1
    assert result.board.filled == 2
    assert result.extra["quality"] == "full"
