"""用同一交付物契约编排 Plan、任务拆解、状态板执行与组装。"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src.code.product_agent.contracts import SECTION_KEYS, SECTION_TITLES

from .contracts import (
    AskUserItem,
    InfoFrame,
    LoopConfig,
    LoopReport,
    PlanContext,
    PlanDraft,
    Suggestion,
    Task,
    TaskBoard,
    stable_signature,
)
from .fallback import annotate_replan, classify_quality, revise_board, should_replan
from .loop import TaskBoardLoop
from .plan_mode import (
    direct_generate,
    load_frame,
    render_plan_document,
    save_frame,
    should_plan_reasons,
)
from .plan_mode import PlanModeSession
from .requester import JsonRequester, OutputError, RequestError
from .review import review_conditions
from .storage import atomic_write_text
from .task_board import split_tasks
from .templates import (
    PRODUCT_DESIGN_TEMPLATE,
    DocumentTemplate,
    TemplateConfirm,
    TemplateInput,
    propose_template,
    resolve_template,
)

AnswersProvider = Callable[[list[AskUserItem]], dict[str, str]]

# 缺口清单落盘目录（F2/L12）：只在 allow_partial=True 时写入，默认行为不碰文件。
OUTPUT_DIR = Path("outputs/plan_loop_agent")

# 提问轮次上限（F1/N8）：只约束"问用户"，不约束 loop 续跑次数。
MAX_ASK_ROUNDS = 2


class _AutoAnswers:
    """§2.8.4 的做法：取每题的推荐答案（无推荐则跳过，按假设收口）。

    B1（§6.2）：程序自动采用默认建议 → 来源标记 ``assumed_auto``，
    不得进入已确认条款（Session 依 ``answer_sources`` 判定）。
    """

    def __init__(self) -> None:
        self.answer_sources: dict[str, str] = {}

    def __call__(self, questions: list[AskUserItem]) -> dict[str, str]:
        answers: dict[str, str] = {}
        self.answer_sources = {}
        for q in questions:
            rec = q.recommended_answer()
            if rec:
                answers[q.question] = rec
                self.answer_sources[q.question] = "assumed_auto"
        return answers


auto_answers = _AutoAnswers()


def cli_answers(questions: list[AskUserItem]) -> dict[str, str]:
    """交互式回答：打印问题卡，按序号选建议或直接输入；回车=采纳推荐答案。"""
    answers: dict[str, str] = {}
    for q in questions:
        print(f"\n需要确认：{q.question}")
        for i, s in enumerate(q.suggestion, start=1):
            mark = "（推荐，回车即采纳）" if s.recommand else ""
            print(f"  {i}. {s.suggest_answer}{mark} —— {s.suggest_reason}")
        try:
            raw = input("选择序号 / 直接输入你的答案 / 回车采纳推荐：").strip()
        except EOFError:
            return answers
        if not raw:
            recommended = next((s.suggest_answer for s in q.suggestion if s.recommand), "")
            if recommended:
                answers[q.question] = recommended
            continue
        if raw.isdigit() and 1 <= int(raw) <= len(q.suggestion):
            answers[q.question] = q.suggestion[int(raw) - 1].suggest_answer
        else:
            answers[q.question] = raw
    return answers


@dataclass
class PlanLoopResult:
    user_text: str
    draft: PlanDraft
    plan_document: str                 # 自然语言计划书（§2.6）
    board: TaskBoard
    board_warnings: list[str]
    report: LoopReport
    document: str = ""                 # 程序组装的最终文档
    extra: dict = field(default_factory=dict)
    plan_context: PlanContext | None = None


@dataclass
class AssemblyResult:
    """F2/N3：带缺口的组装结果——文档 + 质量档位 + 缺口清单。"""

    document: str
    quality: str                       # full / partial / blocked
    gaps: list[str] = field(default_factory=list)
    slots: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "quality": self.quality,
            "gaps": list(self.gaps),
            "slots": list(self.slots),
        }


def _ordered_template_keys(
    template: Iterable[str] | Mapping[str, str] | set[str] | None,
    board: TaskBoard,
) -> list[str]:
    """把 template 归一成有序槽位列表；set 按默认 8 槽顺序稳定输出。"""
    if template is None:
        keys = list(board.slots)
    elif isinstance(template, Mapping):
        keys = list(template.keys())
    else:
        raw = list(template)
        if set(raw) <= set(SECTION_KEYS):
            keys = [k for k in SECTION_KEYS if k in set(raw)]
        else:
            keys = raw
    # board 里有但 template 没写的槽位不丢（缺口可见优先）
    for key in board.slots:
        if key not in keys:
            keys.append(key)
    return keys


def _template_title(key: str, template: Iterable[str] | Mapping[str, str] | None) -> str:
    if isinstance(template, Mapping) and key in template:
        return str(template[key])
    return SECTION_TITLES.get(key, key)


def _section_body(content: Any, title: str) -> str:
    body = str(content).strip()
    heading, _, rest = body.partition("\n")
    if re.sub(r"^#{1,6}\s+", "", heading).strip() == title and heading.startswith("#"):
        return rest.lstrip()
    return body


def assemble_with_gaps(
    board: TaskBoard,
    summaries: dict[str, str] | None = None,
    *,
    title: str,
    template: TemplateInput = None,
    gaps: list[str] | None = None,
) -> AssemblyResult:
    """F2/N3/L12：允许部分槽位的组装器（v0.2 opt-in，原函数不动）。

    ``template`` 可以是槽位键序列、``{key: 中文标题}`` 映射或 None（取板内槽位）。
    ``gaps`` 是外部追加的缺口（如 LoopReport.open_questions）；函数始终会从
    board 状态再派生一份，避免调用方漏报。质量档位：全填且无 blocked=full，
    有填有缺=partial，一格未填=blocked——三种档位都产出非空文档。
    """
    summaries = summaries or {}
    contract = template if isinstance(template, DocumentTemplate) else board.template
    keys = list(contract.keys) if contract else _ordered_template_keys(template, board)
    deliverable_of = {t.result_slot: t.deliverable for t in board.tasks}
    titles = contract.titles if contract else {k: _template_title(k, template) for k in keys}

    filled = [k for k in keys if board.slots.get(k)]
    required = contract.required_keys if contract else set(keys)
    missing = [k for k in keys if k in required and k not in filled]
    blocked_tasks = [t for t in board.tasks if t.status == "blocked"]
    # P3-2：质量档位统一由 fallback.classify_quality（单一判定源）计算，
    # 传入参与判定的有序槽位键；文档头部与 result.extra 永远同口径。
    if contract:
        done = {t.result_slot for t in board.tasks if t.status == "done"}
        quality = "full" if not missing and required <= done and not gaps else ("partial" if filled else "blocked")
    else:
        quality = classify_quality(board, keys=keys)

    derived_gaps: list[str] = []
    for t in blocked_tasks:
        derived_gaps.append(f"{t.id} {t.title} → blocked（需人工复核或补充信息）")
    for key in missing:
        derived_gaps.append(f"{titles[key]}（{key}）→ 槽位未填")
    if contract:
        derived_gaps.extend(f"{titles[t.result_slot]}：{t.review_note}" for t in board.tasks
                            if t.result_slot in titles and t.status == "done" and t.review_note)
    all_gaps: list[str] = []
    for item in list(gaps or []) + derived_gaps:
        if item not in all_gaps:
            all_gaps.append(item)

    if contract and contract.reader_facing and quality == "full":
        return AssemblyResult(
            document=assemble_board_document(board, summaries, title=title, template=contract),
            quality=quality, gaps=all_gaps, slots=filled,
        )

    lines = [f"# {title}", "", f"> 交付质量：{quality}", "",
             "## 文档摘要", "", "| 部分 | 概要 |", "| --- | --- |"]
    for key in filled:
        summary = summaries.get(key, "").strip() or deliverable_of.get(key, "（无概要）")
        lines.append(f"| {titles[key]} | {summary} |")
    lines += ["", "## 缺口清单", ""]
    lines += [f"- {g}" for g in all_gaps] or ["- （无）"]
    for key in filled:
        lines += ["", f"## {titles[key]}", "", _section_body(board.slots[key], titles[key])]
    lines.append("")
    return AssemblyResult(document="\n".join(lines), quality=quality,
                          gaps=all_gaps, slots=filled)


def assemble_board_document(
    board: TaskBoard,
    summaries: dict[str, str] | None = None,
    *,
    title: str,
    template: DocumentTemplate | None = None,
) -> str:
    """在必需章节齐备时，按模板渲染摘要和正文。

    摘要表的概要来自模型随正文生成的一句话 ``summaries``（缺失时回退
    任务板的 ``deliverable``——"这一节干什么"）；**绝不截断正文充当概要**。

    调用者可以显式传入模板，分段恢复则使用任务板中的契约。
    """
    contract = template or board.template or PRODUCT_DESIGN_TEMPLATE
    keys = [key for key in contract.keys if board.slots.get(key)]
    if not contract.required_keys <= set(keys):
        return ""
    summaries = summaries or {}
    deliverable_of = {t.result_slot: t.deliverable for t in board.tasks}
    lines = [f"# {title}", "", "## 文档摘要", "", "| 部分 | 概要 |", "| --- | --- |"]
    titles = contract.titles
    if contract.reader_facing:
        headings = [f"## {titles[key]}\n\n{_section_body(board.slots[key], titles[key])}" for key in keys]
        if title != "自定义交付文档":
            headings.insert(0, f"# {title}")
        return "\n\n".join(headings) + "\n"
    for key in keys:
        summary = summaries.get(key, "").strip() or deliverable_of.get(key, "（无概要）")
        lines.append(f"| {titles[key]} | {summary} |")
    for key in keys:
        lines += ["", f"## {titles[key]}", "", _section_body(board.slots[key], titles[key])]
    lines.append("")
    return "\n".join(lines)


def _write_gap_file(title: str, *, quality: str, slots: list[str],
                    gaps: list[str]) -> Path:
    """F2/L12：把带缺口的结果落盘为 ``*_缺口清单.md``。

    B1 起签名改为显式参数（原 AssemblyResult 调用点已同步）；原子写（§7.3）。
    """
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    gap_path = OUTPUT_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_缺口清单.md"
    gap_lines = [
        f"# {title}：缺口清单", "",
        f"- 交付质量：{quality}",
        f"- 已填槽位：{', '.join(slots) or '（无）'}", "",
        "## 缺口", "",
    ]
    gap_lines += [f"- {g}" for g in gaps] or ["- （无）"]
    atomic_write_text(gap_path, "\n".join(gap_lines) + "\n")
    return gap_path


def continue_loop(
    loop: TaskBoardLoop,
    answers_provider: AnswersProvider | None,
    *,
    progress: Callable[[str], None] | None = None,
) -> tuple[LoopReport, set[str]]:
    """F1/N8：Loop 问答续跑编排（pipeline 与 demo 共用同一口径）。

    - 最多向用户提问 ``MAX_ASK_ROUNDS`` 轮（按任务号去重：同一任务改写措辞的
      追问不再重复打扰用户）；
    - P2-1：两轮提问预算用尽后，**此前未问过**任务的新问题不再向用户提问，
      按假设关闭（记入全局约束 + suppress_need_info）并继续 ``loop.run()``
      直到收敛/触顶——不再留下 pending 导致默认组装出空文档；
    - 被回答/按假设关闭的任务经 ``loop.requeue_blocked(only=...)`` 级联复活。

    返回 (最后一次 LoopReport, 已被问过/已按假设关闭的任务号集合)。
    """
    asked_tasks: set[str] = set()
    ask_rounds = 0
    loop_runs = 0
    # 首跑 + 两轮提问后的续跑 + 每个任务至多一次"新问题按假设关闭"的续跑
    max_loop_runs = MAX_ASK_ROUNDS + 1 + len(loop.board.tasks)
    report: LoopReport | None = None
    while loop_runs < max_loop_runs:
        report = loop.run()
        loop_runs += 1
        pending_questions: list[tuple[str, str]] = []
        for q in report.open_questions:
            m = re.match(r"^(T\d+)", q)
            task_id = m.group(1) if m else q
            if task_id not in asked_tasks:      # 按任务号去重：改写措辞的追问不再提示用户
                pending_questions.append((task_id, q))
        if not pending_questions:
            break
        if report.finished_reason == "slots_filled":
            break
        if answers_provider is None:
            break
        if ask_rounds >= MAX_ASK_ROUNDS:
            # P2-1：提问预算用尽——不再向用户提问，按假设关闭新问题后继续收敛
            new_ids = {task_id for task_id, _ in pending_questions}
            for task_id, q in pending_questions:
                asked_tasks.add(task_id)
                loop.suppress_need_info.add(task_id)
                loop.global_constraints += (
                    f"\n- （已按假设关闭）{q} → 提问预算（两轮）已用尽，"
                    "采用最小范围假设作为结论"
                    "（正文按此假设撰写并标注为假设/待确认项）；该问题已关闭，不得再向用户确认"
                )
                if progress:
                    progress(f"⚠ 提问预算已用尽，{task_id} 的新问题按假设关闭：{q[:60]}")
            loop.stall_rounds = 0   # 按假设关闭是有效推进，重置停滞计数
            loop.requeue_blocked(only=new_ids)   # 级联复活下游 blocked
            continue
        ask_rounds += 1
        loop.stall_rounds = 0   # 补充信息/假设关闭是有效推进，重置停滞计数
        for task_id, q in pending_questions:
            # L8/F7：采纳 report 里该任务对应的模型推荐默认值（demo 已是这个口径）
            default = (report.question_defaults or {}).get(task_id, "")
            if default:
                suggestion = Suggestion(
                    suggest_answer=default,
                    suggest_reason="模型推荐默认答案，回车即采纳",
                    recommand=True,
                )
            else:
                suggestion = Suggestion(
                    suggest_answer="按行业常见做法先给建议方案",
                    suggest_reason="先按假设推进，标注待验证",
                    recommand=True,
                )
            got = answers_provider([AskUserItem(question=q, suggestion=[suggestion])])
            value = got.get(q, "")
            asked_tasks.add(task_id)
            # 无论"采纳答案"还是"按假设跳过"，该任务的提问通道都就此关闭
            loop.suppress_need_info.add(task_id)
            if value:
                loop.global_constraints += f"\n- （已确认）{q} → {value}"
            else:
                loop.global_constraints += (
                    f"\n- （已按假设关闭）{q} → 采用最小范围假设作为结论"
                    "（正文按此假设撰写并标注为假设/待确认项）；该问题已关闭，不得再向用户确认"
                )
        # 只解除"被回答/按假设关闭"的任务；fatal 违规保持 blocked（§4.8 回退任务板修正）
        loop.requeue_blocked(only=set(asked_tasks))  # §4.6：blocked + 用户补充 → pending
    assert report is not None   # max_loop_runs >= 1，首轮 loop.run() 必已执行
    still_blocked = {task.id for task in loop.board.tasks if task.status == "blocked"}
    report.open_questions = [
        question for question in report.open_questions
        if question.partition(" ")[0] not in asked_tasks
        or question.partition(" ")[0] in still_blocked
    ]
    return report, asked_tasks


def _split_failed_result(
    *,
    user_text: str,
    draft: PlanDraft,
    session: PlanModeSession,
    plan_document: str,
    exc: Exception,
    title: str,
    allow_partial: bool,
    template: Any,
    required: set[str],
    should_info: tuple[bool, list[str]] | None,
    session_id: str | None,
    frame_dir: Path | None,
    progress: Callable[[str], None] | None,
) -> PlanLoopResult:
    """P2-5：拆任务连续失败（或空计划书）时的优雅收口——不向调用方抛未捕获异常。

    返回可解释的 blocked 结果：计划书保留、失败原因写进 warnings/gaps；
    allow_partial=True 时仍产出带缺口清单的文档。
    """
    note = (f"拆任务失败：{str(exc)[:200]}——已按 blocked 收口，未生成任务板；"
            "可重跑一次或把需求写得更明确后再试")
    if progress:
        progress(f"✗ {note}")
    fail_task = Task(
        id="S0", title="拆任务失败（已 blocked 收口）",
        deliverable="说明拆任务失败原因与下一步建议",
        done_when=["记录失败原因"], result_slot="plan", status="blocked",
    )
    board = TaskBoard(tasks=[fail_task], slots={"plan": None})
    report = LoopReport(board=board, finished_reason="split_failed",
                        open_questions=[note])
    result = PlanLoopResult(
        user_text=user_text, draft=draft, plan_document=plan_document,
        board=board, board_warnings=[note], report=report,
        plan_context=session.context(template) if isinstance(template, DocumentTemplate) else None,
    )
    # B1（§6.1 第 4 条）：拆解失败携带的结构化缺口（requirement_id/task_id/reason）
    exc_gaps = getattr(exc, "gaps", None)
    if exc_gaps:
        result.extra["split_gaps"] = list(exc_gaps)
    result.extra["quality"] = classify_quality(board)
    result.extra["gaps"] = [note]
    if allow_partial:
        assembly = assemble_with_gaps(
            board, summaries={}, title=title,
            template=template if template is not None else required,
            gaps=[note],
        )
        result.document = assembly.document
        result.extra["quality"] = assembly.quality
        result.extra["gaps"] = assembly.gaps
        result.extra["gaps_path"] = str(_write_gap_file(
            title, quality=assembly.quality, slots=assembly.slots, gaps=assembly.gaps))
    result.extra["asked_tasks"] = set()
    result.extra["plan_completed"] = session.completed
    result.extra["assumptions"] = session.assumptions
    result.extra["plan_confirmation"] = session.confirmation
    if should_info is not None:
        result.extra["should_plan"] = should_info[0]
        result.extra["should_plan_reasons"] = should_info[1]
    if session_id:
        result.extra["frame_path"] = str(
            save_frame(session_id, session.frame, base_dir=frame_dir)
        )
    return result


def _plan_only_result(user_text: str, draft: PlanDraft, plan: PlanContext,
                      reason: str, *, confirmation: str = "pending") -> PlanLoopResult:
    task = Task(id="P0", title="计划书", deliverable="供评审的计划书",
                done_when=["计划书非空"], result_slot="plan",
                status="done" if plan.ready or reason == "plan_stopped" else "blocked")
    board = TaskBoard(tasks=[task], slots={"plan": plan.document}, plan=plan)
    report = LoopReport(board=board, finished_reason=reason, open_questions=plan.open_items)
    return PlanLoopResult(
        user_text, draft, plan.document, board, [], report, plan_context=plan,
        document=plan.document if reason == "plan_stopped" else "",
        extra={"quality": "blocked", "plan_confirmation": confirmation, "gaps": plan.open_items},
    )


def review_board(board: TaskBoard, requester: JsonRequester) -> list[str]:
    template = board.template
    if template is None:
        return []
    checks = list(template.integration_checks)
    context = board.execution_context
    if board.strict_review and board.plan and board.plan.user_text.strip():
        context = f"【原始需求】\n{board.plan.user_text}\n\n{context}"
        checks.extend((
            "全文落实原始需求与已确认决定中的交付内容和硬性限制，关键信息可在正文中核对",
            "只把原始需求或已确认决定明确支持的内容写成事实。核对新增的规则、后果、服务承诺和"
            "否定性断言，不能从某项信息未给出或未公开推断它不存在。发现无依据的新断言时指出原句",
        ))
    if not checks:
        return []
    done = {task.result_slot for task in board.tasks if task.status == "done"}
    if not template.required_keys <= done:
        return []
    content = "\n\n".join(f"## {section.title}\n{board.slots[section.key]}"
                          for section in template.sections if board.slots.get(section.key))
    signature = stable_signature(content, context, checks)
    if signature == board.delivery_review_signature:
        return []
    try:
        gaps = review_conditions(requester, content, checks, context=context)
    except (OutputError, RequestError) as exc:
        return [f"跨章节验收暂不可用：{exc}"]
    if not gaps:
        board.delivery_review_signature = signature
    return gaps


def run_plan_loop(
    user_text: str,
    *,
    answers_provider: AnswersProvider = auto_answers,
    title: str = "产品设计文档",
    requester: JsonRequester | None = None,
    global_constraints: str = "",
    plan_rounds: int | None = None,
    loop_config: LoopConfig | None = None,
    required_slots: Iterable[str] | None = None,
    progress: Callable[[str], None] | None = None,
    allow_partial: bool = False,
    # ---- P1/D11 opt-in：默认全部关闭/为 None 时行为等同 P0 基线 ----
    use_should_plan: bool = False,
    enable_react: bool = False,
    enable_replan: bool = False,
    confirm_provider: Any = None,
    template: TemplateInput = None,
    document_type: str | None = None,
    template_confirm: TemplateConfirm | None = None,
    template_fallback: Callable[[str], DocumentTemplate | None] | None = None,
    plan_only: bool = False,
    resume_plan: PlanContext | None = None,
    session_id: str | None = None,
    frame_dir: Path | None = None,
) -> PlanLoopResult:
    """三阶段全链路。

    ``answers_provider``：Plan 模式的提问与 Loop 中 blocked 任务的提问都
    经它向用户征答；``auto_answers`` 取推荐答案（离线/自动跑），
    ``cli_answers`` 为交互式。blocked 任务获得答案后回 ``pending`` 继续
    Loop（§4.8：用户补充信息 → blocked → pending）。
    ``progress``：流式进度回调——每一轮/每次请求/每个裁决实时输出
    （demo 传 ``lambda m: print(m, flush=True)``）。
    ``allow_partial``：v0.2 opt-in（默认 False，完全等于 v0.1）。True 时用
    ``assemble_with_gaps`` 输出部分文档 + 质量档位，并把缺口清单落盘到
    ``outputs/plan_loop_agent/``。
    """
    requester = requester or JsonRequester(progress=progress)
    strict_review = isinstance(template, DocumentTemplate) or document_type is not None
    if resume_plan is not None:
        if template is not None or required_slots or document_type:
            raise ValueError("续写计划时使用已保存模板，请先确认新的交付物后再重新规划")
        template = resume_plan.template
        strict_review = resume_plan.strict_review
    if document_type == "auto":
        if template is not None or required_slots:
            raise ValueError("自动选择与显式模板或槽位冲突")
        try:
            candidate, reason = propose_template(user_text, requester)
        except (OutputError, RequestError) as exc:
            reason = f"模板推荐失败：{exc}"
            chosen_template = template_fallback(reason) if template_fallback else None
            if chosen_template is None:
                context = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text=user_text, ready=False,
                                      document=f"# 待选择交付物模板\n\n{reason}\n", open_items=[reason])
                return _plan_only_result(user_text, PlanDraft(), context, "template_failed")
            contract = chosen_template
        else:
            selected = template_confirm(candidate, reason) if template_confirm else None
            if not selected:
                outline = "\n".join(f"- {section.title}（{section.key}）" for section in candidate.sections)
                context = PlanContext(template=candidate, user_text=user_text, ready=False,
                                      document=f"# 待确认的章节方案\n\n{reason}\n\n{outline}\n",
                                      open_items=["交付物模板待确认"], strict_review=True)
                result = _plan_only_result(user_text, PlanDraft(), context, "template_pending")
                result.extra["template_candidate"] = candidate.model_dump(mode="json")
                return result
            contract = selected if isinstance(selected, DocumentTemplate) else candidate
    else:
        contract = resolve_template(template, slots=required_slots, document_type=document_type)
    required = contract.required_keys
    if title == "产品设计文档":
        title = contract.name

    # N14/N12（opt-in）：恢复信息框架 → should_plan 五条判定 → 信息充分时直接生成。
    frame: InfoFrame | None = None
    should_info: tuple[bool, list[str]] | None = None
    if use_should_plan:
        frame = (load_frame(session_id, base_dir=frame_dir) if session_id else None)
        if frame is None:
            frame = InfoFrame.from_text(user_text)
        should_info = should_plan_reasons(user_text, frame)
        if progress:
            progress(f"◈ should_plan={should_info[0]}：{'；'.join(should_info[1]) or '信息充分'}")
        if (not should_info[0] and not strict_review and resume_plan is None and confirm_provider is None
                and template is None and (contract == PRODUCT_DESIGN_TEMPLATE or contract.keys == ("direct",))):
            delivered = direct_generate(user_text, title=title, template=template)
            direct_task = Task(
                id="D1", title="直接生成交付物", deliverable="信息充分，直接生成",
                done_when=["正文非空"], result_slot="direct", status="done",
            )
            direct_board = TaskBoard(tasks=[direct_task], slots={"direct": delivered.document})
            direct_report = LoopReport(board=direct_board, finished_reason="direct")
            direct_result = PlanLoopResult(
                user_text=user_text, draft=PlanDraft(), plan_document=delivered.document,
                board=direct_board, board_warnings=[], report=direct_report,
                document=delivered.document,
            )
            direct_result.extra.update({
                "quality": delivered.quality, "should_plan": False,
                "should_plan_reasons": should_info[1], "gaps": [],
            })
            if session_id:
                direct_result.extra["frame_path"] = str(
                    save_frame(session_id, frame, base_dir=frame_dir)
                )
            return direct_result

    # 阶段 1：Plan 模式（§2）
    session = PlanModeSession(user_text, requester, title=title, max_rounds=plan_rounds,
                              progress=progress, frame=frame, template=contract,
                              strict_completion=strict_review, resume=resume_plan)
    if (should_info is not None and not should_info[0] and not plan_only
            and resume_plan is None and confirm_provider is None and session_id is None):
        draft = session.draft
        context = PlanContext(template=contract, user_text=user_text,
                              document=f"# {title}\n\n## 目标与范围\n\n{user_text}\n", strict_review=strict_review)
    else:
        try:
            draft = session.run(answers_provider, confirm_provider)
        except RequestError:
            context = session.context(contract)
            return _plan_only_result(user_text, session.draft, context, session.failure_reason)
        context = session.context(contract)
    plan_document = context.document
    if progress:
        # B1（§7.3）：计划状态与缺口数进进度流（三态来自 session/context 准备度检查）
        progress(f"◈ 计划状态：{context.plan_state or session.plan_state}"
                 f"；缺口 {len(context.open_items)} 项")

    # N17：用户"先按这个做"叫停 → 不再拆任务、不执行。
    if session.confirmation == "stop":
        stop_task = Task(
            id="P0", title="计划书确认门叫停", deliverable="仅输出计划书",
            done_when=["计划书非空"], result_slot="plan", status="done",
        )
        stop_board = TaskBoard(tasks=[stop_task], slots={"plan": plan_document})
        stop_report = LoopReport(board=stop_board, finished_reason="plan_stopped")
        stopped = PlanLoopResult(
            user_text=user_text, draft=draft, plan_document=plan_document,
            board=stop_board, board_warnings=[], report=stop_report,
            document=plan_document,
            plan_context=context,
        )
        stopped.extra.update({
            "quality": "blocked", "plan_confirmation": "stop",
            "should_plan": should_info[0] if should_info else None,
        })
        if session_id:
            stopped.extra["frame_path"] = str(
                save_frame(session_id, session.frame, base_dir=frame_dir)
            )
        return stopped
    if not context.ready or plan_only:
        return _plan_only_result(user_text, draft, context,
                                 "plan_ready" if context.ready else "plan_pending",
                                 confirmation=session.confirmation)

    # §5.2 状态归属：Plan 澄清的结论与假设必须流入执行阶段——
    # 否则每个任务都会重新追问 Plan 已经回答过的问题（实测教训）
    inherited = context.constraints()
    initial_constraints = global_constraints
    if inherited:
        global_constraints = (global_constraints + "\n" if global_constraints else "") \
            + "【来自 Plan 模式的澄清结论】\n" + inherited

    # 阶段 2：Plan → 任务板（§3，程序建状态）
    try:
        board, warnings = split_tasks(plan_document, requester, plan=context,
                                      strict_review=strict_review, progress=progress)
    except (RuntimeError, ValueError) as exc:
        # P2-5：拆任务连续失败（3 次未过校验门/请求失败）不把异常抛给 API 调用方
        return _split_failed_result(
            user_text=user_text, draft=draft, session=session,
            plan_document=plan_document, exc=exc, title=title,
            allow_partial=allow_partial, template=contract, required=required,
            should_info=should_info, session_id=session_id,
            frame_dir=frame_dir, progress=progress,
        )
    # D11：未显式开启 ReAct 时，忽略模型声明的 react（保护 P0 默认行为）。
    if not enable_react:
        for task in board.tasks:
            task.execution_mode = "direct"

    # 阶段 3：状态板 Loop（§4）；blocked 拿到用户答案后回 pending 继续
    loop = TaskBoardLoop(board, requester, global_constraints=global_constraints,
                         plan_document=plan_document,
                         config=loop_config, progress=progress,
                         enable_react=enable_react)
    # F1/N8 + P2-1：问答续跑编排（最多问用户两轮；预算用尽后新问题按假设关闭继续收敛）
    report, asked_tasks = continue_loop(loop, answers_provider, progress=progress)

    # N6/D11（opt-in）：重规划两路径。只在 enable_replan 时接线，且受 max_replan 约束。
    if enable_replan and report is not None:
        cfg = loop.config
        need, path, reason = should_replan(board, report, cfg.max_replan)
        if need:
            annotate_replan(report, path, reason)
            replan_count = report.replan_count
            if progress:
                progress(f"⟳ 重规划 {path}：{reason}")
            if path == "plan_to_plan":
                # 路径①：方向变了/blocked 过多 → 回 Plan 重新生成一次。
                replan_session = PlanModeSession(
                    user_text, requester, title=title, max_rounds=plan_rounds,
                    progress=progress, frame=session.frame, template=contract,
                    strict_completion=strict_review,
                )
                replan_session.clarified.update(session.clarified)
                replan_session.assumptions.extend(session.assumptions)
                try:
                    replan_draft = replan_session.run(answers_provider, confirm_provider)
                except RequestError:
                    replan_draft = replan_session.draft
                revised_context = replan_session.context(contract)
                if replan_session.confirmation == "stop":
                    # P2-8：重规划中用户叫停 → 不再拆任务、不跑 Loop，如实交付计划书
                    if progress:
                        progress("■ 重规划中用户叫停：不再拆任务、不进入 Loop")
                    stop_task = Task(
                        id="P0", title="计划书确认门叫停（重规划）",
                        deliverable="仅输出计划书", done_when=["计划书非空"],
                        result_slot="plan", status="done",
                    )
                    stop_board = TaskBoard(tasks=[stop_task], slots={"plan": revised_context.document})
                    stop_report = LoopReport(board=stop_board, finished_reason="plan_stopped")
                    stop_report.replan_count = replan_count
                    stop_report.replan_reason = f"{path}:{reason}｜用户叫停"
                    stopped = PlanLoopResult(
                        user_text=user_text, draft=replan_draft,
                        plan_document=revised_context.document, board=stop_board,
                        board_warnings=[], report=stop_report,
                        document=revised_context.document, plan_context=revised_context,
                    )
                    stopped.extra.update({
                        "quality": "blocked", "plan_confirmation": "stop",
                        "asked_tasks": asked_tasks,
                        "plan_completed": replan_session.completed,
                        "assumptions": replan_session.assumptions,
                        "replan_stopped": True,
                    })
                    if should_info is not None:
                        stopped.extra["should_plan"] = should_info[0]
                        stopped.extra["should_plan_reasons"] = should_info[1]
                    if session_id:
                        stopped.extra["frame_path"] = str(
                            save_frame(session_id, replan_session.frame, base_dir=frame_dir)
                        )
                    return stopped
                try:
                    board, warnings = split_tasks(
                        revised_context.document, requester, plan=revised_context,
                        strict_review=strict_review, progress=progress,
                    )
                except (RuntimeError, ValueError) as exc:
                    # P2-5 同类兜底：重规划拆任务失败不抛异常，保留原任务板收口
                    note = f"重规划拆任务失败（{str(exc)[:160]}）→ 保留原任务板与结果"
                    warnings = [note]
                    if progress:
                        progress(f"✗ {note}")
                    board = loop.board
                    report.replan_reason = f"{path}:{reason}｜拆任务失败"
                    need = False
                if need:
                    draft, context, session = replan_draft, revised_context, replan_session
                    plan_document = context.document
                    if not enable_react:
                        for task in board.tasks:
                            task.execution_mode = "direct"
                    loop = TaskBoardLoop(
                        board, requester, plan_document=plan_document,
                        global_constraints="\n".join(filter(None, (initial_constraints, context.constraints()))),
                        config=cfg, progress=progress, enable_react=enable_react,
                    )
                    report, new_asked = continue_loop(loop, answers_provider, progress=progress)
                    asked_tasks.update(new_asked)
            else:
                # 路径②：fatal/停滞 → 回退任务板修正后重派。
                board = revise_board(board, reason)
                loop.board = board
                loop.summaries = board.summaries
                loop.stall_rounds = 0
                report = loop.run()
            # 新 report 是 loop.run() 新建的：把重规划留痕带过去，保证可追溯。
            report.replan_count = replan_count
            if "拆任务失败" not in report.replan_reason:
                report.replan_reason = f"{path}:{reason}"

    # 交付：槽位 → 12 课契约组装（程序组装，§4.1：没有组装任务）
    result = PlanLoopResult(
        user_text=user_text, draft=draft, plan_document=plan_document,
        board=board, board_warnings=warnings, report=report,
        plan_context=context,
    )
    integration_gaps = review_board(board, requester)
    if allow_partial:
        # F2/N3/L12：部分交付 + 缺口清单落盘（默认 False 时完全走 v0.1 原逻辑）
        # P3-2：质量档位由 assemble_with_gaps 内部统一调用 fallback.classify_quality 判定，
        # 这里不再二次覆盖（文档头部 / extra["quality"] / 缺口清单三处永远一致）。
        assembly = assemble_with_gaps(
            board, summaries=loop.summaries, title=title,
            template=contract, gaps=[*report.open_questions, *integration_gaps],
        )
        result.document = assembly.document
        result.extra["quality"] = assembly.quality
        result.extra["gaps"] = assembly.gaps
        result.extra["gaps_path"] = str(_write_gap_file(
            title, quality=assembly.quality, slots=assembly.slots, gaps=assembly.gaps))
    else:
        if integration_gaps:
            quality = "partial" if board.filled else "blocked"
            result.extra.update(quality=quality, gaps=integration_gaps)
            # B1（§7.3）：Loop 受阻时默认路径也落缺口清单（交付文档仍不产出）
            result.extra["gaps_path"] = str(_write_gap_file(
                title, quality=quality,
                slots=[key for key, value in board.slots.items() if value],
                gaps=integration_gaps))
        else:
            result.document = assemble_board_document(board, summaries=loop.summaries, title=title)
        if strict_review:
            result.extra.setdefault("quality", "full" if result.document else ("partial" if board.filled else "blocked"))
            result.extra.setdefault("gaps", [
                task.last_feedback or f"{task.title} 待完成"
                for task in board.tasks if task.required and task.status != "done"
            ])
            result.extra.setdefault("target_gaps", [
                f"{task.title}：{task.review_note}" for task in board.tasks if task.review_note
            ])
    result.extra["asked_tasks"] = asked_tasks
    result.extra["plan_completed"] = session.completed
    result.extra["assumptions"] = session.assumptions
    result.extra["plan_confirmation"] = session.confirmation
    if should_info is not None:
        result.extra["should_plan"] = should_info[0]
        result.extra["should_plan_reasons"] = should_info[1]
    if session_id:
        result.extra["frame_path"] = str(
            save_frame(session_id, session.frame, base_dir=frame_dir)
        )
    return result
