"""第 13 课三阶段的离线测试：契约、ask_user 循环、拆任务校验门、状态板 Loop。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.code.plan_loop_agent.contracts import (
    AskUserItem,
    LoopConfig,
    PlanDraft,
    PlanEditOp,
    PlanRoundOutput,
    Suggestion,
    Task,
    TaskBoard,
)
from src.code.plan_loop_agent.loop import TaskBoardLoop, invalidate_downstream, verify
from src.code.plan_loop_agent.plan_mode import PlanModeSession, render_plan_document
from src.code.product_agent.contracts import SECTION_KEYS
from src.code.plan_loop_agent.requester import OutputError
from src.code.plan_loop_agent.task_board import split_tasks


# ---------- 契约 ----------

def test_ask_user_at_most_one_recommand():
    with pytest.raises(ValidationError, match="recommand"):
        AskUserItem(question="q", suggestion=[
            Suggestion(suggest_answer="a", suggest_reason="r", recommand=True),
            Suggestion(suggest_answer="b", suggest_reason="r", recommand=True),
        ])


def test_completed_plan_must_have_no_questions():
    with pytest.raises(ValidationError, match="ask_user 必须为空"):
        PlanRoundOutput(
            edit_plan_draft_ops=[PlanEditOp(action="add", target_id="g",
                                            content={"目标": "x"})],
            is_plan_completed=True,
            ask_user=[AskUserItem(question="q", suggestion=[
                Suggestion(suggest_answer="a", suggest_reason="r"),
            ])],
        )


def test_plan_draft_apply_ops_and_rejects():
    draft = PlanDraft()
    assert draft.apply_ops([PlanEditOp(action="add", target_id="goal",
                                       content={"会议目标": "选出前 3"})]) == []
    assert draft.apply_ops([PlanEditOp(action="add", target_id="goal",
                                       content={"会议目标": "重复"})]) != []
    assert draft.apply_ops([PlanEditOp(action="edit", target_id="ghost",
                                       content={"x": "y"})]) != []
    draft.apply_ops([PlanEditOp(action="edit", target_id="goal",
                                content={"会议目标": "选出前 3 并记录理由"})])
    assert "记录理由" in draft.to_text()


# ---------- 阶段 1：Plan 模式 ----------

def _plan_rounds():
    """两轮罐头输出：第一轮 add+提问，第二轮补齐并完成（§2.8.3/2.8.4 缩影）。"""
    round1 = {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "goal", "content": {"会议目标": "选出前 3 个改进项"}},
        ],
        "is_plan_completed": False,
        "ask_user": [
            {"question": "候选项用什么方式排序？", "suggestion": [
                {"suggest_answer": "影响×置信度矩阵", "suggest_reason": "有证据可对齐", "recommand": True},
                {"suggest_answer": "投票", "suggest_reason": "简单", "recommand": False},
            ]},
            {"question": "是否当场确认负责人？", "suggestion": [
                {"suggest_answer": "当场确认", "suggest_reason": "决策人在场", "recommand": True},
                {"suggest_answer": "会后再排期", "suggest_reason": "聚焦", "recommand": False},
            ]},
        ],
    }
    round2 = {
        "edit_plan_draft_ops": [
            {"action": "add", "target_id": "agenda", "content": {"议程": "打分→讨论→确认负责人"}},
        ],
        "is_plan_completed": True,
        "ask_user": [],
    }
    return [round1, round2]


class CannedRequester:
    """按序返回罐头输出的伪请求器（离线，不碰网络）。"""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def request(self, *, payload, instruct, system, spec, ensure, out_model):
        self.calls.append(payload[:30])
        if not self.outputs:
            raise OutputError("罐头用尽")
        return out_model.model_validate(self.outputs.pop(0))


def test_plan_mode_two_rounds_with_answers():
    requester = CannedRequester(_plan_rounds())
    session = PlanModeSession("规划一场复盘会", requester, max_rounds=3)

    def answers(questions):
        return {q.question: q.recommended_answer() for q in questions}

    draft = session.run(answers)
    assert session.completed and len(session.rounds) == 2
    assert draft.entries["goal"]["会议目标"].startswith("选出")
    assert "打分" in draft.to_text()
    assert session.clarified["候选项用什么方式排序？"] == "影响×置信度矩阵"


def test_plan_mode_round_limit_marks_assumptions():
    outputs = _plan_rounds()[:1]  # 只给第一轮：永远不 completed
    session = PlanModeSession("规划", CannedRequester(outputs), max_rounds=1)
    draft = session.run(lambda qs: {})  # 用户全部跳过
    assert session.completed
    assert session.assumptions  # 未回答的缺口按假设收口（§2.5 停止条件）
    assert "排序" in "；".join(session.assumptions)


def test_render_plan_document():
    draft = PlanDraft()
    draft.apply_ops([PlanEditOp(action="add", target_id="goal",
                                content={"会议目标": "选出前 3"})])
    md = render_plan_document(draft, title="复盘会")
    assert md.startswith("# 计划：复盘会") and "会议目标" in md


# ---------- 阶段 2：拆任务 ----------

def _split_payload(slots):
    tasks = []
    deps = []
    for i, slot in enumerate(slots):
        tasks.append({
            "title": f"写作{slot}一节",
            "deliverable": f"{slot} 一节（300–500 字）",
            "done_when": ["覆盖该部分要点", "有具体判断"],
            "result_slot": slot,
            "depends_on": list(deps),
        })
        deps = [f"T{i + 1}"]
    return {"tasks": tasks}


EIGHT = list(SECTION_KEYS)


def test_split_tasks_builds_board():
    requester = CannedRequester([_split_payload(EIGHT)])
    board, issues = split_tasks("计划书文本", requester, required_slots=set(EIGHT))
    assert [t.id for t in board.tasks] == [f"T{i}" for i in range(1, 9)]
    assert all(t.status == "pending" for t in board.tasks)   # 程序建状态
    assert set(board.slots) == set(EIGHT)
    assert board.tasks[-1].depends_on  # 顺序依赖成链


def test_split_tasks_rejects_cycle():
    bad = {"tasks": [
        {"title": "a", "deliverable": "d", "done_when": ["x"],
         "result_slot": "a", "depends_on": ["T2"]},
        {"title": "b", "deliverable": "d", "done_when": ["x"],
         "result_slot": "b", "depends_on": ["T1"]},
    ]}
    with pytest.raises(RuntimeError, match="成环"):
        split_tasks("计划书", CannedRequester([bad, bad]), max_attempts=2)  # 两次尝试同样的坏输入


def test_split_tasks_merges_duplicate_slots_instead_of_rejecting():
    # 回归（实测）：复杂计划里模型会为同一槽位建两个任务 → 程序按规则 6 自动合并
    dup = {"tasks": [
        {"title": "架构", "deliverable": "实现方案：架构部分（500 字）",
         "done_when": ["有分层职责"], "result_slot": "implementation"},
        {"title": "里程碑", "deliverable": "实现方案：里程碑与成本（300 字）",
         "done_when": ["有里程碑表"], "result_slot": "implementation"},
    ]}
    board, issues = split_tasks("计划书", CannedRequester([dup, dup]), max_attempts=2)
    assert len(board.tasks) == 1
    assert "架构" in board.tasks[0].title and "里程碑" in board.tasks[0].title
    assert set(board.tasks[0].done_when) == {"有分层职责", "有里程碑表"}
    assert any("自动合并" in i for i in issues)

    asm = {"tasks": [
        {"title": "组装文档", "deliverable": "把全文拼起来", "done_when": ["x"],
         "result_slot": "final"},
    ]}
    with pytest.raises(RuntimeError, match="组装任务"):
        split_tasks("计划书", CannedRequester([asm, asm]), max_attempts=2)


def test_split_tasks_accepts_long_deliverable():
    # 回归（实测）：复杂章节的交付描述需要 >120 字的描述空间（上限 200）
    long_deliv = "实现方案章节，" + "覆盖要点" * 30 + "建议 2500-4000 字。"
    assert len(long_deliv) > 120
    payload = {"tasks": [
        {"title": "实现方案", "deliverable": long_deliv, "done_when": ["有分层与里程碑"],
         "result_slot": "implementation"},
    ]}
    board, _ = split_tasks("计划书", CannedRequester([payload, payload]))
    assert board.tasks[0].deliverable == long_deliv


def test_split_tasks_requires_required_slots():
    bad = _split_payload(["background"])
    with pytest.raises(RuntimeError, match="未覆盖"):
        split_tasks("计划书", CannedRequester([bad, bad]),
                    required_slots=set(EIGHT), max_attempts=2)


def test_split_tasks_normalizes_dep_references():
    # 模型给意图：小写编号 / 顺序号 / 槽位名都应解析（实测 "t1" 曾被误判不存在）
    payload = {"tasks": [
        {"title": "a", "deliverable": "d", "done_when": ["x"], "result_slot": "background"},
        {"title": "b", "deliverable": "d", "done_when": ["x"],
         "result_slot": "users", "depends_on": ["t1"]},          # 小写编号
        {"title": "c", "deliverable": "d", "done_when": ["x"],
         "result_slot": "value", "depends_on": ["1", "2"]},      # 顺序号混用
        {"title": "d", "deliverable": "d", "done_when": ["x"],
         "result_slot": "scenarios", "depends_on": ["users"]},   # 槽位名
    ]}
    board, _ = split_tasks("计划书", CannedRequester([payload, payload]))
    assert board.task("T2").depends_on == ["T1"]
    assert board.task("T3").depends_on == ["T1", "T2"]
    assert board.task("T4").depends_on == ["T2"]


def test_split_tasks_rejects_unresolvable_dep():
    bad = {"tasks": [
        {"title": "a", "deliverable": "d", "done_when": ["x"], "result_slot": "background"},
        {"title": "b", "deliverable": "d", "done_when": ["x"],
         "result_slot": "users", "depends_on": ["第九个任务"]},
    ]}
    with pytest.raises(RuntimeError, match="依赖无法解析"):
        split_tasks("计划书", CannedRequester([bad, bad]), max_attempts=2)


# ---------- 阶段 3：状态板 Loop ----------

def make_board() -> TaskBoard:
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


def _gen_output(content, met=True, need_info="", need_info_default="", summary=""):
    return {"content": content, "summary": summary,
            "self_check": [{"criterion": "c", "met": met, "note": "n"}],
            "need_info": need_info, "need_info_default": need_info_default}


class LoopCanned:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.requested_tasks: list[str] = []

    def request(self, **kwargs):
        if not self.outputs:
            raise AssertionError("罐头用尽")
        import re

        m = re.search(r"【任务】(T\d+)", kwargs.get("payload", ""))
        self.requested_tasks.append(m.group(1) if m else "?")
        from src.code.plan_loop_agent.loop import GenerationOutput

        return GenerationOutput.model_validate(self.outputs.pop(0))


def test_loop_selects_by_dependency_and_fills_slots():
    outputs = [
        _gen_output("业务问题与目标结果。" + "细" * 130),
        _gen_output("三类角色与需求。" + "细" * 130),
    ]
    loop = TaskBoardLoop(make_board(), LoopCanned(outputs))
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    assert [t.status for t in report.board.tasks] == ["done", "done"]
    assert report.board.progress() == "已填槽位 2/2"
    assert report.logs[0].task_id == "T1"  # 依赖顺序


def test_loop_need_info_blocks_then_answer_unblocks():
    outputs = [
        _gen_output("背景。" + "细" * 130),
        _gen_output("草稿。", need_info="MVP 范围未确认：只做提取还是连任务系统？"),
    ]
    loop = TaskBoardLoop(make_board(), LoopCanned(outputs),
                         config=LoopConfig(max_attempts_per_task=2, max_rounds=6, stall_limit=99))
    first = loop.run()
    assert first.board.task("T2").status == "blocked"
    assert any("MVP" in q for q in first.open_questions)

    # 用户补充信息 → blocked 回 pending（§4.6）→ 下一轮通过
    loop.global_constraints += "\n- MVP 范围 → 只做提取+提醒"
    loop.board.task("T2").status = "pending"
    loop.open_questions.clear()
    loop.outputs_holder = None
    loop.requester = LoopCanned([_gen_output("功能范围已确认后的一节。" + "细" * 130)])
    second = loop.run()
    assert second.board.progress() == "已填槽位 2/2"
    assert second.finished_reason == "slots_filled"


def test_verify_rules():
    from src.code.plan_loop_agent.loop import GenerationOutput

    task = Task(id="T1", title="t", deliverable="d", done_when=["x"], result_slot="s")
    assert verify(task, GenerationOutput(**_gen_output("短", met=True))).kind == "retryable"
    bad = _gen_output("正文。" + "细" * 130)
    bad["content"] = "试点已完成，确认率 70%。"
    assert verify(task, GenerationOutput(**bad)).kind == "fatal"
    assert verify(task, GenerationOutput(**_gen_output("正文。" + "细" * 130))).kind == "pass"

    # 回归（实测误伤）：产品域的"已完成"（行动项状态）不是边界违规
    domain = _gen_output(
        "当行动项被标记为已完成时，系统会自动推送提醒并将状态回流到看板。" + "细" * 130,
        met=True,
    )
    assert verify(task, GenerationOutput(**domain)).kind == "pass"

    # 回归（实测误伤）：写作任务自身的完成（"方案已完成设计"）也不是边界违规
    design = _gen_output(
        "与任务系统对接的方式采用通用待办接口，对接方案的设计已完成，清单如下。" + "细" * 130,
        met=True,
    )
    assert verify(task, GenerationOutput(**design)).kind == "pass"

    # 明确的外部系统声称仍是 fatal
    claim = _gen_output("本方案已接入飞书任务系统，消息推送已上线。" + "细" * 130, met=True)
    assert verify(task, GenerationOutput(**claim)).kind == "fatal"


def test_suppressed_need_info_converts_to_retry():
    # 用户按假设关闭提问后，同一任务再次 need_info 应转为带假设反馈的重试
    board = make_board()
    outputs = [
        _gen_output("背景。" + "细" * 130),                                  # T1 pass
        _gen_output("初稿。", need_info="提醒渠道未确认，请选择渠道？"),        # T2 ni → 被关闭转重试
        _gen_output("初稿二。", need_info="请务必确认提醒渠道？"),             # T2 ni → 仍被关闭转重试
        _gen_output("按假设完成的用户章节。" + "细" * 130),                    # T2 pass
    ]
    lines: list[str] = []
    loop = TaskBoardLoop(make_board(), LoopCanned(outputs),
                         config=LoopConfig(max_attempts_per_task=4, max_rounds=8,
                                           stall_limit=99),
                         progress=lines.append)
    loop.suppress_need_info.add("T2")
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    assert report.board.task("T2").status == "done"
    assert report.board.task("T2").attempts == 2   # 两次 need_info 被关闭转重试；通过不计
    assert sum(1 for ln in lines if "按假设关闭" in ln) == 2


def test_invalidate_downstream_only_affects_dependents():
    board = make_board()
    board.slots["background"] = "旧背景"
    board.task("T1").status = "done"
    board.slots["users"] = "旧用户"
    board.task("T2").status = "done"
    invalidated = invalidate_downstream(board, "background")
    assert "background" in invalidated and "users" in invalidated
    assert board.task("T1").status == "pending"
    assert board.slots["users"] is None


def test_loop_stall_not_premature_and_progress_streams():
    # 回归：filled_before 曾在写入后采样 → 每轮都被计为"停滞"，8 任务 Loop 会提前停机
    from src.code.product_agent.contracts import SECTION_KEYS

    slots = list(SECTION_KEYS)
    tasks, deps = [], []
    for i, s in enumerate(slots, start=1):
        tasks.append(Task(id=f"T{i}", title=s, deliverable=f"{s} 一节",
                          done_when=["有具体内容"], result_slot=s, depends_on=list(deps)))
        deps = [f"T{i}"]
    board = TaskBoard(tasks=tasks)
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)
    lines: list[str] = []
    loop = TaskBoardLoop(
        board, LoopCanned([_gen_output(f"{s}。" + "细" * 130) for s in slots]),
        config=LoopConfig(stall_limit=1, max_rounds=24), progress=lines.append,
    )
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    assert report.board.progress() == "已填槽位 8/8"
    assert sum(1 for ln in lines if ln.startswith("▶ ")) == 8      # 每轮都有流式进度
    assert sum(1 for ln in lines if ln.startswith("✓ ")) == 8


def test_need_info_carries_recommended_default():
    board = make_board()
    outputs = [
        _gen_output("背景。" + "细" * 130),
        _gen_output("初稿。", need_info="提醒渠道未确认？",
                    need_info_default="先按仅 Web 端站内展示，站内信/邮件列为后续扩展"),
    ]
    loop = TaskBoardLoop(make_board(), LoopCanned(outputs),
                         config=LoopConfig(max_rounds=4, stall_limit=99))
    report = loop.run()
    assert report.board.task("T2").status == "blocked"
    assert report.question_defaults.get("T2") == "先按仅 Web 端站内展示，站内信/邮件列为后续扩展"


def test_assemble_board_document_allows_long_sections():
    # 回归（实测）：T5 正文 1564 字超过 12 课 ProductSection 的 1200 上限导致组装崩溃
    from src.code.plan_loop_agent.pipeline import assemble_board_document

    long_text = "功能方案正文。" + "细" * 1564
    board = TaskBoard(tasks=[
        Task(id=f"T{i + 1}", title=s, deliverable=f"{s} 一节", done_when=["x"],
             result_slot=s, depends_on=([f"T{i}"] if i else []))
        for i, s in enumerate(SECTION_KEYS)
    ])
    for k in SECTION_KEYS:
        board.slots[k] = _gen_output("占位。")["content"]
    board.slots["features"] = long_text
    document = assemble_board_document(board, title="测试交付")
    assert "## 功能方案" in document
    assert long_text in document          # 长节完整保留，不截断不报错
    assert "## 文档摘要" in document


def test_board_carries_overall_goal():
    # 任务板冗余自描述：goal 从计划书首节提取并写进 JSON（单文件可读）
    plan_md = "# 计划：复盘会\n\n## 目标与范围\n选出前 3 个改进项并记录理由；两周内交付。\n\n## 议程\n打分→讨论"
    goal = __import__("src.code.plan_loop_agent.task_board", fromlist=["overall_goal_from_plan"]).overall_goal_from_plan(plan_md)
    assert goal.startswith("选出前 3 个改进项")
    board, _ = split_tasks(plan_md, CannedRequester([_split_payload(EIGHT), _split_payload(EIGHT)]),
                           required_slots=set(EIGHT))
    assert board.goal == goal
    assert '"goal"' in board.model_dump_json()


def test_loop_resume_keeps_done_and_retries_blocked():
    # 断点续跑：done 任务不重跑（不消耗请求），blocked 重置后补跑
    board = make_board()
    board.slots["background"] = "上一轮已写好的背景"
    board.task("T1").status = "done"
    board.task("T2").status = "blocked"   # 上一轮网络失败遗留
    gen = LoopCanned([_gen_output("新用户章节。" + "细" * 130)])
    loop = TaskBoardLoop(board, gen, config=LoopConfig(max_rounds=4, stall_limit=99))
    assert loop.requeue_blocked() == 1        # 断点续跑入口：blocked → pending
    report = loop.run()
    assert report.finished_reason == "slots_filled"
    assert gen.requested_tasks == ["T2"]      # 只补跑 T2，done 不重跑
    assert report.board.slots["background"] == "上一轮已写好的背景"  # done 槽位原样保留
    assert report.board.progress() == "已填槽位 2/2"


def test_resolve_ask_prompts_then_executes(monkeypatch):
    # pipeline 启动 → 提示输入需求 → 带着需求开始执行
    from src.code.plan_loop_agent.demo import resolve_ask

    monkeypatch.setattr("builtins.input", lambda _: "做一个周报自动生成器")
    assert resolve_ask("pipeline", "") == "做一个周报自动生成器"


def test_resolve_ask_enter_falls_back_to_builtin_case(monkeypatch):
    from src.code.plan_loop_agent.demo import DEFAULT_ASK, resolve_ask

    monkeypatch.setattr("builtins.input", lambda _: "")
    assert resolve_ask("pipeline", "") == DEFAULT_ASK


def test_resolve_ask_explicit_flag_skips_prompt(monkeypatch):
    from src.code.plan_loop_agent.demo import resolve_ask

    def no_input(_):
        raise AssertionError("显式 --ask 不应触发输入提示")

    monkeypatch.setattr("builtins.input", no_input)
    assert resolve_ask("pipeline", "显式需求") == "显式需求"
    assert resolve_ask("split", "") == ""   # split/loop 不消费需求，也不提示


class FullPipelineCanned(CannedRequester):
    """按请求类型分发的全链路罐头：Plan 轮次 → 拆任务 → 8 槽生成。"""

    def __init__(self, plan_outputs, split_output, loop_outputs):
        self.plan_outputs = list(plan_outputs)
        self.split_output = split_output
        self.loop_outputs = list(loop_outputs)
        self.progress = None

    def request(self, **kwargs):
        instruct = kwargs.get("instruct", "")
        if "自检" in instruct:
            out = self.loop_outputs.pop(0)
        elif "翻译" in instruct:
            out = self.split_output
        else:
            out = self.plan_outputs.pop(0)
        return kwargs["out_model"].model_validate(out)


def test_run_plan_loop_end_to_end_offline():
    # 集成回归：曾因重构残留变量在收尾 NameError——离线全链路可即时暴露
    from src.code.plan_loop_agent.pipeline import run_plan_loop

    gen_outputs = [
        {"content": f"{s}章节。" + "细" * 130,
         "self_check": [{"criterion": "c", "met": True, "note": "n"}],
         "need_info": "", "need_info_default": ""}
        for s in SECTION_KEYS
    ]
    requester = FullPipelineCanned(_plan_rounds(), _split_payload(list(SECTION_KEYS)), gen_outputs)
    result = run_plan_loop("规划一场复盘会", requester=requester)

    assert result.extra["asked_tasks"] is not None      # 收尾留痕（曾在此处 NameError）
    assert result.plan_document.startswith("# 计划：")
    assert len(result.board.tasks) == 8
    assert result.report.finished_reason == "slots_filled"
    assert result.document.startswith("# ") and "## 产品背景" in result.document


def test_requeue_blocked_revives_downstream_cascade():
    # 回归（实测）：T6 被回答复活后，因它级联 blocked 的下游 T8 仍挂着"上游未完成"标记，
    # 导致 7/8 收口。requeue 必须级联复活下游。
    tasks, deps = [], []
    for i, s in enumerate(["background", "interaction", "implementation", "risks"], start=1):
        tasks.append(Task(id=f"T{i}", title=s, deliverable=f"{s} 一节", done_when=["x"],
                          result_slot=s, depends_on=list(deps)))
        deps = [f"T{i}"]
    board = TaskBoard(tasks=tasks)
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)
    board.task("T2").status = "blocked"   # 被用户回答的根
    board.task("T3").status = "blocked"   # 因 T2 级联
    board.task("T4").status = "blocked"   # 因 T3 级联
    loop = TaskBoardLoop(board, LoopCanned([
        _gen_output(f"{s}。" + "细" * 130) for s in
        ["interaction", "implementation", "risks"]
    ]), config=LoopConfig(max_rounds=8, stall_limit=99))
    revived = loop.requeue_blocked(only={"T2"})
    assert revived == 3                    # 根 + 级联下游一并复活
    assert all(t.status == "pending" for t in board.tasks)


def test_assemble_summary_uses_real_summary_not_content_slice():
    # 回归（用户实测）：摘要表曾用 content[:50] 截断拼接，撞上小标题/列表变成碎片
    from src.code.plan_loop_agent.pipeline import assemble_board_document

    long_text = "一、蛇移动：游戏运行于固定网格棋盘（40×30）……" + "细" * 1400
    tasks, deps = [], []
    for i, s in enumerate(SECTION_KEYS, start=1):
        tasks.append(Task(id=f"T{i}", title=s, deliverable=f"{s} 一节（含要点清单）",
                          done_when=["x"], result_slot=s, depends_on=list(deps)))
        deps = [f"T{i}"]
    board = TaskBoard(tasks=tasks)
    for k in SECTION_KEYS:
        board.slots[k] = _gen_output("占位。")["content"]
    board.slots["features"] = long_text
    board.slots["background"] = "背景正文。" + "细" * 130
    summaries = {"features": "覆盖贪吃蛇 MVP 的四个功能模块与不做清单",
                 "background": "交代产品定位与两周边界"}
    document = assemble_board_document(board, summaries=summaries, title="测试交付")

    assert "覆盖贪吃蛇 MVP 的四个功能模块与不做清单" in document
    assert "交代产品定位与两周边界" in document
    assert long_text[:50] not in document.split("## 功能方案")[0]   # 摘要区无正文截断
    assert "（无概要）" not in document

    # 模型没给概要时 → 回退任务的 deliverable（"这一节干什么"），仍不截正文
    document2 = assemble_board_document(board, summaries={}, title="测试交付")
    assert "features 一节（含要点清单）" in document2
    assert long_text[:50] not in document2.split("## 功能方案")[0]


def test_plan_document_and_clarified_flow_into_loop_payload(monkeypatch):
    # 回归（架构级实测教训）：Plan 澄清的结论与计划书必须流入每个任务的生成上下文，
    # 否则换任何需求，首轮必然出现"反复追问已澄清信息"→ blocked → stall 提前停机
    from src.code.plan_loop_agent.pipeline import run_plan_loop

    captured = []

    gen_outputs = [
        {"content": f"{s}章节。" + "细" * 130,
         "summary": f"{s} 概要", "self_check": [{"criterion": "c", "met": True, "note": "n"}],
         "need_info": "", "need_info_default": ""}
        for s in SECTION_KEYS
    ]
    requester = FullPipelineCanned(_plan_rounds(), _split_payload(list(SECTION_KEYS)), gen_outputs)

    orig_request = requester.request
    def capturing(**kwargs):
        captured.append(kwargs.get("payload", ""))
        return orig_request(**kwargs)
    requester.request = capturing

    result = run_plan_loop("规划一场复盘会", requester=requester)
    gen_payloads = [p for p in captured if "【任务】" in p]
    assert gen_payloads, "应有任务生成请求"
    assert all("【计划书】" in p for p in gen_payloads)          # 计划书全文进每个任务
    assert any("（已澄清）" in p for p in gen_payloads)          # 澄清结论流入生成上下文
    assert result.report.finished_reason == "slots_filled"


def test_plan_edit_op_allows_multi_topic_content():
    # 回归（实测）：复杂需求下模型自然写多主题条目 → 契约放宽为 1–4 个主题，不再拒绝
    from src.code.plan_loop_agent.contracts import PlanEditOp

    op = PlanEditOp.model_validate({"action": "add", "target_id": "plan_7", "content": {
        "需求分析": "输出需求文档", "功能设计": "输出功能设计文档",
        "流水线门禁": "各阶段确认后回填",
    }})
    draft = PlanDraft()
    assert draft.apply_ops([op]) == []
    assert "流水线门禁" in draft.to_text()

    with pytest.raises(ValidationError, match="主题数过多"):
        PlanEditOp.model_validate({"action": "add", "target_id": "x", "content": {
            f"主题{i}": "细节" for i in range(9)}})   # 程序级兜底上限 8
    with pytest.raises(ValidationError, match="不能为空"):
        PlanEditOp.model_validate({"action": "add", "target_id": "x",
                                   "content": {"主题": "  "}})


def test_plan_mode_corrective_retry_on_output_error():
    # 回归（实测）：第 2 轮契约校验失败曾直接炸掉整条 pipeline → 现在带原因重试一次
    from src.code.plan_loop_agent.plan_mode import PlanModeSession

    class FlakyPlanRequester:
        def __init__(self):
            self.calls = 0
            self.progress = None
        def request(self, *, payload, instruct, system, spec, ensure, out_model):
            self.calls += 1
            if self.calls == 1:
                raise OutputError("罐头：坏输出")
            from src.code.plan_loop_agent.contracts import PlanRoundOutput
            return PlanRoundOutput.model_validate({
                "edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                         "content": {"目标": "选出前 3"}}],
                "is_plan_completed": True, "ask_user": [],
            })

    lines: list[str] = []
    session = PlanModeSession("规划", FlakyPlanRequester(), max_rounds=2,
                              progress=lines.append)
    draft = session.run(lambda qs: {})
    assert draft.entries["goal"]["目标"] == "选出前 3"
    assert any("带原因重试" in ln for ln in lines)


def test_edit_merges_and_preserves_unmentioned_topics():
    # 回归（实测）：多主题条目被 edit 部分修改时，未提及的主题不得丢失
    from src.code.plan_loop_agent.contracts import PlanEditOp, PlanDraft

    draft = PlanDraft()
    draft.apply_ops([PlanEditOp(action="add", target_id="plan_7", content={
        "需求分析": "输出需求文档", "功能设计": "输出功能设计文档", "流水线门禁": "阶段确认",
    })])
    draft.apply_ops([PlanEditOp(action="edit", target_id="plan_7",
                                content={"需求分析": "需求文档 v2，含验收标准"})])
    entry = draft.entries["plan_7"]
    assert entry["需求分析"] == "需求文档 v2，含验收标准"   # 被改的主题更新
    assert entry["功能设计"] == "输出功能设计文档"           # 未提及的主题保留
    assert entry["流水线门禁"] == "阶段确认"


def test_oversized_op_and_round_cap_tolerated():
    # 回归（核对结论①③）：超 4 主题的单 op 不再拒绝；单轮超 8 条 ops 截断并告警（不静默）
    from src.code.plan_loop_agent.contracts import PlanEditOp, PlanRoundOutput
    from src.code.plan_loop_agent.plan_mode import PlanModeSession

    big_op = PlanEditOp.model_validate({
        "action": "add", "target_id": "plan_x",
        "content": {f"主题{i}": f"细节{i}" for i in range(6)},   # 6 主题 > 4：接受
    })
    assert len(big_op.content) == 6

    nine_ops = [{"action": "add", "target_id": f"p{i}", "content": {f"主题{i}": "细节"}}
                for i in range(9)]
    session = PlanModeSession("需求", CannedRequester([{
        "edit_plan_draft_ops": nine_ops, "is_plan_completed": False, "ask_user": [],
    }]), max_rounds=2)
    session.step(lambda qs: {})
    assert len(session.draft.entries) == 8                    # 只应用前 8 条
    assert any("仅应用前 8 条" in w for w in session.warnings)


def test_plan_spec_matches_instruct_topic_limit():
    # 核对结论③：PLAN_SPEC 的 op 描述与 PLAN_INSTRUCT 的主题数约定保持一致
    from src.code.plan_loop_agent.plan_mode import PLAN_INSTRUCT, PLAN_SPEC

    assert "1–4 个主题" in PLAN_INSTRUCT
    assert "1–4 个主题" in PLAN_SPEC["edit_plan_draft_ops"][1]
