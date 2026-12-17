"""阶段 3：任务状态板驱动的收敛 Loop（notebook 13 §4）。

每轮五件事（§4.1）：选一项任务 → 生成结果 → 对照 done_when 检查 →
写回状态 → 判断是否收敛。

与 ReAct Loop 的区别（§4.2）：下一项任务由**程序**选择，模型只负责
"把这一项做好"；停止靠槽位填满 / 全部终止 / 预算 / 停滞。

验收两层（§4.5）：确定性检查（程序：长度、边界措辞）+ 语义自检
（模型随结果输出 self_check）。裁决：pass 写槽位；retryable 带缺口
反馈回 pending；blocked（need_info）向用户提问；重试耗尽也转 blocked。
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from pydantic import BaseModel, Field

from .contracts import (
    LENGTH_POLICY,
    Guidance,
    LoopConfig,
    ProgressLog,
    LoopReport,
    ReviewVerdict,
    RoundLog,
    Task,
    TaskBoard,
    TaskReviewResult,
)
from .guidance import ProgressLedger, build_guidance, judge_progress
from .requester import JsonRequester, OutputError, RequestError
from .review import fold_failures, review_conditions, review_requirements

LOOP_SYSTEM = "你是文档写作的执行者，一次只完成分配的一个任务，只输出结构化结果。"

LOOP_INSTRUCT = """根据任务要求生成该部分内容，并做完成自检。
要求：
1. content 只写这一部分正文，不写其他部分；按 deliverable 的字数范围写；
2. 对照 done_when 逐条自检：self_check 每条对应一项 done_when，met 说明是否满足，note 给一句依据；
3. 不得声称外部动作已完成：写"计划 / 建议 / 待确认"，不写"已接入 / 已上线 / 已部署"这类对项目里程碑的虚假声称（产品流程状态词除外）；
4. 缺少无法自行补充的信息时：need_info 填要问用户的一个问题，need_info_default 给出你推荐的默认处理方式（一句话，用户可直接采纳），content 先按该默认假设写并标注；信息够就都留空字符串；
5. 只输出 JSON 对象：content / summary / self_check / need_info / need_info_default。"""

GEN_SPEC: dict[str, tuple[Any, str, bool]] = {
    "content": ("str", "该槽位的正文", True),
    "summary": ("str", "一句话概要：本节写了什么/覆盖什么（≤40 字，独立成句，不摘抄正文）", True),
    "self_check": ([dict], "逐条对照 done_when：{criterion, met(bool), note}", True),
    "need_info": ("str", "缺失需要问用户的问题；没有则空字符串", True),
    "need_info_default": ("str", "该问题的推荐默认处理方式（用户可回车采纳）；没有则空字符串", False),
}

MAX_CONTENT = 3000


class GenerationOutput(BaseModel):
    content: str = Field(min_length=1)
    summary: str = Field(default="")
    self_check: list[dict] = Field(min_length=1)
    need_info: str = ""
    need_info_default: str = ""

    def met_ratio(self) -> float:
        if not self.self_check:
            return 0.0
        met = sum(1 for c in self.self_check if c.get("met") is True)
        return met / len(self.self_check)

    def unmet_feedback(self) -> str:
        parts = []
        for c in self.self_check:
            if c.get("met") is not True:
                parts.append(f"未满足「{c.get('criterion')}」：{c.get('note', '')}")
        return "；".join(parts)


# 确定性边界检查（§4.5 程序层）：不得声称**本项目的外部动作**已完成。
# 只认明确的外部系统/里程碑声称（已接入 X、试点已完成…）；
# 产品域词汇（"任务标记为已完成"）与写作任务自身的完成（"方案已完成设计"）都是合法内容。
PROJECT_DONE_PATTERNS = (
    r"已接入", r"已对接", r"已上线", r"已部署", r"已打通",
    r"已完成试点", r"试点已完成", r"已完成对接", r"已完成接入",
)
MIN_CONTENT = LENGTH_POLICY.min_content  # N10/L10：与 task_board 共用同一 policy 常量源
SUPPRESS_RETRY_BUDGET = 2   # 假设关闭后的重试预算：模型坚持再问也最多两轮，之后 blocked 收口


def verify(task: Task, output: GenerationOutput, *,
           requester: JsonRequester | None = None, context: str = "",
           section_title: str = "",
           requirement_clauses: str = "") -> ReviewVerdict:
    """两层验收：程序确定性检查 → 模型语义自检。合成四类裁决。

    优先级：need_info（blocked）→ 边界违规（fatal，不论长短）→
    长度（retryable）→ 自检（retryable/pass）。
    """
    if output.need_info.strip():
        return ReviewVerdict(kind="blocked", question=output.need_info.strip(),
                             default=output.need_info_default.strip())
    content = output.content.strip()
    for pattern in PROJECT_DONE_PATTERNS:
        m = re.search(pattern, content)
        if m:
            # 误伤修复（与 task_board N18 同源）：否定语境的提及不是虚假声称。
            # 正文写「不声称已接入 / 不含已上线功能」属合规表述；肯定式声称
            # 「本方案已接入飞书任务系统」仍判 fatal。
            from .contracts import hit_in_negation_context

            if hit_in_negation_context(content, m.start()):
                continue
            ctx = content[max(0, m.start() - 24):m.end() + 24]
            return ReviewVerdict(
                kind="fatal",
                feedback=f"正文声称本项目外部动作已完成（命中“{m.group(0)}”，"
                         f"上下文：…{ctx}…）——违反规则 9：该动作只能以计划/建议/"
                         "待确认的形式出现在方案中",
            )
    minimum_chars = task.min_chars or min(MIN_CONTENT, task.max_chars or MIN_CONTENT)
    maximum_chars = task.max_chars or max(MAX_CONTENT, minimum_chars)
    if len(content) < minimum_chars:
        return ReviewVerdict(kind="retryable", feedback=f"正文过短（{len(content)} 字），至少需要 {minimum_chars} 字")
    if len(content) > maximum_chars:
        return ReviewVerdict(kind="retryable", feedback=f"正文过长（{len(content)} 字），上限为 {maximum_chars} 字")
    if task.review_with_evidence:
        if requester is None:
            return ReviewVerdict(kind="retryable", feedback="缺少正文评审请求器")
        minimum = task.minimum_done_when or [
            criterion for criterion in task.done_when if criterion not in task.target_done_when
        ]
        manuscript = f"## {section_title}\n\n{content}" if section_title else content
        # B1（§7.1）：需求条款口径并入评审上下文
        review_context = context + (f"\n【相关需求条款】\n{requirement_clauses}"
                                    if requirement_clauses else "")
        try:
            outcome = review_requirements(requester, manuscript, minimum,
                                          context=review_context)
            failures = fold_failures(outcome, {f"C{i}": c
                                               for i, c in enumerate(minimum, 1)})
            if failures:
                return ReviewVerdict(kind="retryable",
                                     feedback="最低验收未通过：" + "、".join(failures),
                                     findings=outcome.findings,
                                     content_fingerprint=outcome.content_fingerprint)
            target_gaps = review_conditions(requester, manuscript,
                                            task.target_done_when, context=review_context)
        except (OutputError, RequestError) as exc:
            return ReviewVerdict(kind="retryable", feedback=f"正文评审失败：{exc}")
        return ReviewVerdict(kind="pass", findings=outcome.findings,
                             content_fingerprint=outcome.content_fingerprint,
                             feedback="目标线差距：" + "、".join(target_gaps) if target_gaps else "")
    unmet = output.unmet_feedback()
    if unmet:
        return ReviewVerdict(kind="retryable", feedback=f"完成自检未全过：{unmet}。请补足后重新生成本部分")
    if output.met_ratio() < 1.0:
        return ReviewVerdict(kind="retryable", feedback="自检项缺失，请逐条对照 done_when 给出 self_check")
    verdict = ReviewVerdict(kind="pass")
    if task.minimum_done_when or task.target_done_when:
        # N4：只在显式分级时做二次判定；旧任务零行为差异。
        from .fallback import grade_verdict   # 局部导入：fallback 不反向 import loop
        return grade_verdict(task, output, verdict)
    return verdict


class TaskBoardLoop:
    """状态板 Loop：程序选任务、做验收、写状态与槽位；模型只生成内容。"""

    def __init__(
        self,
        board: TaskBoard,
        requester: JsonRequester,
        *,
        global_constraints: str = "",
        plan_document: str = "",
        upstream_digest_chars: int = 160,
        config: LoopConfig | None = None,
        progress: Callable[[str], None] | None = None,
        enable_react: bool = False,
        persist: Callable[[TaskBoard], None] | None = None,
    ) -> None:
        self.board = board
        self.requester = requester
        self.global_constraints = global_constraints
        self.plan_document = plan_document or (board.plan.document if board.plan else "")
        if not global_constraints:
            self.global_constraints = board.execution_context or (board.plan.constraints() if board.plan else "")
        self.digest_chars = upstream_digest_chars
        self.config = config or LoopConfig()
        self.progress = progress
        self.suppress_need_info: set[str] = set()        # 用户按假设关闭提问的任务
        self.suppress_retry_counts: dict[str, int] = {}  # 关闭后允许的重试次数（防无限）
        self.question_defaults: dict[str, str] = {}      # blocked 问题的推荐默认答案
        self.violations: list[str] = []                  # fatal 边界违规（回退计划书/任务板修正）
        self.summaries = board.summaries
        self.logs: list[RoundLog] = []
        self.open_questions: list[str] = []
        self.stall_rounds = 0
        self.ledger = ProgressLedger()            # N2：进度账本（与 RoundLog 分工）
        self.enable_react = enable_react          # D11：False 时忽略模型声明的 react
        # B1（§7.1）：可选逐次快照回调——默认 None 时零 I/O（离线测试封闭性不变）
        self.persist = persist
        self.warnings: list[str] = []

    def _tell(self, msg: str) -> None:
        if self.progress:
            self.progress(msg)

    def _persist_snapshot(self) -> None:
        """B1（§7.1）：提交后逐次落盘——失败按「最后有效快照」语义记录，不炸回路。"""
        if self.persist is None:
            return
        try:
            self.persist(self.board)
        except Exception as exc:  # noqa: BLE001——任何落盘异常都不向上传播
            self.warnings.append(f"快照落盘失败：{exc}")
            self.persist = None   # 防止同一故障每轮重复刷屏

    def _requirement_clauses(self, task: Task) -> str:
        """B1（§7.1）：本任务相关条款文本（requirement_ids ∩ 计划条款）。"""
        plan_reqs = self.board.plan.requirements if self.board.plan else []
        if not task.requirement_ids or not plan_reqs:
            return ""
        related = [r for r in plan_reqs if r.id in task.requirement_ids]
        return "\n".join(f"- [{r.id}]（{r.kind}/{r.status}）{r.text}" for r in related)

    def _verify(self, task: Task, output: GenerationOutput) -> ReviewVerdict:
        context = self.global_constraints
        if task.review_with_evidence and self.board.plan and self.board.plan.user_text.strip():
            context = f"【原始需求】\n{self.board.plan.user_text}\n\n{context}"
        if task.review_with_evidence and task.depends_on:
            context += "\n【上游已验收章节】\n" + "\n".join(self._upstream_excerpts(task))
        title = self.board.template.titles.get(task.result_slot, "") if self.board.template else ""
        return verify(task, output, requester=self.requester, context=context,
                      section_title=title,
                      requirement_clauses=self._requirement_clauses(task))

    def requeue_blocked(self, only: set[str] | None = None) -> int:
        """把 blocked 任务重置回 pending（§4.6：用户补充/假设推进 → 重新可执行）。

        ``only``：只复活这些任务（通常是"被用户回答"的根任务）；
        **级联复活**——根的下游 blocked 任务只要依赖不再被 blocked 卡住，
        一并复活（它们会重新走正常生成与验收）。fatal 违规的不会进入
        用户提问流程，因此不会被此方法误复活。断点续跑（only=None）
        则复活全部。返回重置数。
        """
        count = 0
        revived: set[str] = set()
        for t in self.board.tasks:
            if t.status == "blocked" and (only is None or t.id in only):
                t.status = "pending"
                t.attempts = 0
                revived.add(t.id)
                count += 1
        # 级联复活：下游 blocked 任务的依赖不再被 blocked 卡住 → 一并复活
        changed = True
        while changed:
            changed = False
            for t in self.board.tasks:
                if t.status == "blocked" and t.id not in revived:
                    deps_clear = all(
                        (self.board.task(d).status in ("pending", "running", "done"))
                        or (self.board.task(d).id in revived)
                        for d in t.depends_on
                    )
                    if deps_clear:
                        t.status = "pending"
                        t.attempts = 0
                        revived.add(t.id)
                        count += 1
                        changed = True
        return count

    # ---- §4.3 选择规则：依赖满足 → 优先关键路径 → 优先补空槽 → 板序 ----
    def select(self) -> Task | None:
        ready = [
            t for t in self.board.tasks
            if t.status == "pending"
            and all(self.board.task(d).status == "done" for d in t.depends_on)
        ]
        if not ready:
            # N5：依赖被 blocked 卡住时，不整板停摆——优先选无依赖的独立任务继续。
            independent = [
                t for t in self.board.tasks
                if t.status == "pending" and not t.depends_on
            ]
            return independent[0] if independent else None

        def rank(t: Task) -> tuple[int, int, int]:
            dependents = sum(1 for x in self.board.tasks if t.id in x.depends_on)
            slot_filled = 1 if self.board.slots.get(t.result_slot) else 0
            return (-dependents, slot_filled, self.board.tasks.index(t))

        return sorted(ready, key=rank)[0]

    def _upstream_excerpts(self, task: Task) -> list[str]:
        upstream = []
        for dep in task.depends_on:
            dep_task = self.board.task(dep)
            content = self.board.slots.get(dep_task.result_slot) or ""
            limit = MAX_CONTENT if task.review_with_evidence else self.digest_chars
            excerpt = str(content)[:limit]
            suffix = "…" if len(str(content)) > limit else ""
            upstream.append(f"- [{dep_task.title}] {excerpt}{suffix}")
        return upstream

    def _payload(self, task: Task, guide: Any = None) -> str:
        done_when = "\n".join(f"  - {c}" for c in task.done_when)
        blocks = [f"【任务】{task.id} {task.title}",
                  f"【交付物】{task.deliverable}",
                  f"【完成条件 done_when】\n{done_when}"]
        if task.review_with_evidence:
            blocks.append("【最低验收】\n" + "\n".join(task.minimum_done_when))
            if task.target_done_when:
                blocks.append("【目标验收】\n" + "\n".join(task.target_done_when))
        if task.min_chars is not None or task.max_chars is not None:
            minimum = task.min_chars or min(MIN_CONTENT, task.max_chars or MIN_CONTENT)
            maximum = task.max_chars or max(MAX_CONTENT, minimum)
            blocks.append(f"【本节字数】{minimum}–{maximum} 字。计划书中整份文档的篇幅约束由各节共同满足。")
        if self.board.template is not None:
            section = next((s for s in self.board.template.sections if s.key == task.result_slot), None)
            if section is not None:
                blocks.append(f"【章节职责】{section.title} {section.purpose}。正文从内容开始，由组装器写章节标题。")
        # B1（§7.1）：任务带 requirement_ids 时按条款过滤注入（上下文压缩），否则传整份计划书
        plan_reqs = self.board.plan.requirements if self.board.plan else []
        related = ([r for r in plan_reqs if r.id in task.requirement_ids]
                   if task.requirement_ids else [])
        if related:
            clause_lines = []
            for r in related:
                measure = ""
                if r.measure is not None and r.measure.value is not None:
                    measure = f"（{r.measure.operator}{r.measure.value}{r.measure.unit}"
                    if r.measure.denominator:
                        measure += f"，分母：{r.measure.denominator}"
                    measure += "）"
                clause_lines.append(f"- [{r.id}]（{r.kind}/{r.status}）{r.text}{measure}")
            blocks += ["", "【本任务相关需求条款】（验收口径以此为准）", "\n".join(clause_lines)]
        elif self.plan_document.strip():
            blocks += ["", "【计划书】（全局输入：范围、假设与已澄清信息以此为准）",
                       self.plan_document.strip()]
        if self.board.plan and self.board.plan.user_text.strip():
            blocks.append(f"【原始需求】\n{self.board.plan.user_text}\n"
                          "保留用户明确给出的事实和约束。未提供的事实、服务、规则或承诺留空。"
                          "不得从某项信息未给出或未公开推断该项服务或事实不存在，也不要自行补充后果。")
        blocks += ["【上游槽位摘要】（已有的命名、状态和约束直接沿用）",
                   "\n".join(self._upstream_excerpts(task)) or "（无）",
                   f"【全局约束】{self.global_constraints or '（无）'}"]
        if guide is not None:
            # N2：软指引注入模型输入；只提示方向，不替代程序裁决。
            blocks += ["【软指引 Guidance】（方向提示，状态仍由程序持有）",
                       guide.model_dump_json(ensure_ascii=False)]
        return "\n".join(blocks)

    def _retry_payload_note(self, feedback: str) -> str:
        return f"\n【上一轮未通过验收】{feedback}\n请针对缺口补足后重新生成本部分。"

    def run(self, answers_provider=None) -> LoopReport:
        """跑到收敛条件之一：槽位全填 / 全部终止 / 预算 / 停滞。"""
        cfg = self.config
        rounds = 0
        while True:
            if all(t.status in ("done", "blocked") for t in self.board.tasks):
                reason = ("slots_filled" if self.board.filled == len(self.board.slots)
                          else "all_terminal")
                break
            if rounds >= cfg.max_rounds:
                reason = "budget"
                break
            if self.stall_rounds >= cfg.stall_limit:
                reason = "stall"
                break

            task = self.select()
            if task is None:
                # 有 running 之外的 pending 但依赖未满足——它们被 blocked 的上游卡住
                for t in self.board.tasks:
                    if t.status == "pending" and any(
                        self.board.task(d).status == "blocked" for d in t.depends_on
                    ):
                        t.status = "blocked"
                        t.attempts = t.attempts  # 状态由程序写，模型无权改
                if all(t.status in ("done", "blocked") for t in self.board.tasks):
                    reason = "all_terminal"
                    break
                self.stall_rounds += 1
                self.logs.append(RoundLog(
                    round=rounds + 1, action="stall_note",
                    progress=self.board.progress(),
                    note="无可派发任务（依赖未满足）",
                ))
                rounds += 1
                continue

            rounds += 1
            filled_before = self.board.filled   # 轮首采样：停滞判定看"本轮是否填了新槽位"
            task.status = "running"
            guide = build_guidance(
                self.board, task, self.ledger,
                overall_goal=self.board.goal or self.plan_document,
                plan_document=self.plan_document,
                # P2-7：budget_left 统一为次数口径——外层传剩余轮数
                budget_left=max(0.0, float(cfg.max_rounds - rounds)),
            )
            self._tell(f"▶ 第 {rounds} 轮：选中 {task.id} {task.title}"
                       f"（槽位 {task.result_slot}，已填 {self.board.filled}/{len(self.board.slots)}）")
            # N20：retryable 不再在 running 原位内层重试，而是回 pending(attempts+1)，
            # 由外层 select 重新派发；反馈存在 Task.last_feedback 里随 payload 注入。
            feedback = task.last_feedback
            task.last_feedback = ""      # 已取出；下一轮若有新 verdict 再写回
            transition = ""
            verdict: ReviewVerdict | None = None
            while True:
                if feedback:
                    self._tell(f"↻ {task.id} 第 {task.attempts + 1} 次尝试：{feedback[:60]}")
                self.requester.progress = self._tell
                self._tell(f"⏳ 生成 {task.id} 内容中…")
                payload = self._payload(task, guide)
                if feedback:
                    payload += self._retry_payload_note(feedback)

                # N1/D7：内层 ReAct opt-in——只有显式 execution_mode=react 且
                # enable_react=True 才分派；默认 direct 路径零行为差异。
                if self.enable_react and task.execution_mode == "react":
                    from .react import run_react  # 局部导入避免 loop ↔ react 环

                    # P2-4：恢复该任务上次未完成的内层草稿，blocked 回答后不从头重写
                    outcome = run_react(
                        task, self.board, guide, self.requester,
                        ledger=self.ledger, verify_fn=self._verify, progress=self._tell,
                        initial_draft=task.react_draft,
                        context=self.global_constraints,
                    )
                    if outcome.kind == "pass":
                        task.react_draft = ""          # 已交付，清掉持久化草稿
                        output = GenerationOutput(
                            content=outcome.content,
                            summary=outcome.summary or task.deliverable,
                            self_check=[{"criterion": c, "met": True, "note": "内层 submit 已裁决"}
                                        for c in (task.minimum_done_when or task.done_when)],
                        )
                        verdict = ReviewVerdict(kind="pass", feedback=outcome.feedback)
                    elif outcome.kind == "blocked":
                        # P2-4：保留内层草稿——任务复活后 run_react 从该草稿继续
                        task.react_draft = outcome.content or task.react_draft
                        output = GenerationOutput(
                            content="（内层请求信息）", summary="",
                            self_check=[{"criterion": "need_info", "met": False}],
                            need_info=outcome.question,
                        )
                        verdict = self._verify(task, output)
                    else:
                        # P2-4：预算退出同样保留草稿，重试时接着写
                        task.react_draft = outcome.content or task.react_draft
                        output = GenerationOutput(
                            content="（内层预算退出）", summary="",
                            self_check=[{"criterion": "react", "met": False}],
                        )
                        verdict = ReviewVerdict(
                            kind="retryable" if task.attempts + 1 < cfg.max_attempts_per_task else "blocked",
                            feedback=f"内层 ReAct 未收敛：{outcome.reason or outcome.feedback}",
                        )
                else:
                    try:
                        output = self.requester.request(
                            payload=payload, instruct=LOOP_INSTRUCT, system=LOOP_SYSTEM,
                            spec=GEN_SPEC, ensure=["content", "self_check", "need_info"],
                            out_model=GenerationOutput,
                        )
                        verdict = self._verify(task, output)
                    except (OutputError, RequestError) as exc:
                        task.attempts += 1
                        verdict = ReviewVerdict(
                            kind="retryable" if task.attempts < cfg.max_attempts_per_task else "blocked",
                            feedback=f"生成失败: {str(exc)[:160]}",
                        )
                        if verdict.kind == "retryable":
                            # 网络抖动（DNS/连接失败）常持续数秒：指数退避后再打，
                            # 避免两次重试落在同一个故障窗口里（实测教训）
                            delay = min(8.0, 2.0 * task.attempts)
                            self._tell(f"… 请求失败，{delay:.0f}s 后重试")
                            time.sleep(delay)
                            task.status = "pending"
                            task.last_feedback = verdict.feedback
                            transition = f"running→pending(attempts={task.attempts})"
                            self._tell(f"↩ {task.id} 生成失败回 pending，由 select 重派")
                            break
                if verdict.kind == "pass":
                    # L7：上游重跑成功 → 先失效下游旧槽位（不含自己），再写自己的新结果。
                    invalidated = invalidate_downstream(
                        self.board, task.result_slot, include_self=False,
                    )
                    if invalidated:
                        self._tell(f"↻ 上游变化已失效下游槽位：{', '.join(invalidated)}")
                    self.board.slots[task.result_slot] = output.content.strip()
                    # 概要优先用模型自述；缺失则回退任务的 deliverable（"这一节干什么"）
                    self.summaries[task.result_slot] = (output.summary.strip()
                                                        or task.deliverable)
                    task.status = "done"
                    task.last_feedback = ""
                    task.review_note = verdict.feedback
                    transition = "running→done"
                    # B1（§4/审查修复）：仅条款相关任务（requirement_ids ∩ 计划条款）
                    # 的逐准则证据落板——通用 done_when 准则不进 requirement_reviews，
                    # 默认路径（无结构化条款）该字段恒空（§6.1）
                    plan_reqs = self.board.plan.requirements if self.board.plan else []
                    clause_linked = bool(task.requirement_ids) and bool(plan_reqs)
                    if verdict.findings and clause_linked:
                        self.board.requirement_reviews.append(TaskReviewResult(
                            task_id=task.id, verdict="pass",
                            findings=list(verdict.findings),
                            content_fingerprint=verdict.content_fingerprint,
                            note=verdict.feedback))
                    self._persist_snapshot()
                    self._tell(f"✓ {task.id} 通过验收，槽位 {task.result_slot} 已写入"
                               f"（{len(output.content)} 字）")
                    break
                if verdict.kind == "retryable" and task.attempts + 1 < cfg.max_attempts_per_task:
                    task.attempts += 1
                    task.last_feedback = verdict.feedback
                    task.status = "pending"
                    transition = f"running→pending(attempts={task.attempts})"
                    self._tell(f"↩ {task.id} 验收 retryable → pending（attempts={task.attempts}），"
                               "由 select 重派")
                    break
                if verdict.kind == "fatal":
                    task.status = "blocked"
                    task.attempts += 1
                    task.last_feedback = ""
                    transition = f"running→blocked(fatal,attempts={task.attempts})"
                    self.violations.append(f"{task.id} 边界违规：{verdict.feedback}")
                    self._tell(f"⛔ {task.id} 边界违规（不计入用户提问，需回退任务板）："
                               f"{verdict.feedback[:80]}")
                    break
                if verdict.kind == "blocked" and task.id in self.suppress_need_info:
                    # 提问已按假设关闭：不再接受 need_info，转为带假设反馈的重试；
                    # 重试预算独立计数（SUPPRESS_RETRY_BUDGET 次），不受 attempts 上限挤压
                    count = self.suppress_retry_counts.get(task.id, 0)
                    if count >= SUPPRESS_RETRY_BUDGET:
                        pass  # 预算耗尽 → 走下方 blocked 收口（缺口可见）
                    else:
                        self.suppress_retry_counts[task.id] = count + 1
                        task.attempts += 1
                        verdict = ReviewVerdict(
                            kind="retryable",
                            feedback="该问题已按用户假设关闭——采用【全局约束】中登记的假设作为结论，"
                                     "按它完成本部分并在正文中标注为假设/待确认；"
                                     "不得再提出该问题或任何变体的确认请求",
                        )
                        self._tell(f"↻ {task.id} 提问已按假设关闭，转重试（第 {count + 1} 次）")
                        task.status = "pending"
                        task.last_feedback = verdict.feedback
                        transition = f"running→pending(attempts={task.attempts})"
                        self._tell(f"↩ {task.id} 反馈回写 → pending，由 select 重派")
                        break
                # blocked：重试耗尽或模型主动 need_info
                task.status = "blocked"
                task.attempts += 1
                task.last_feedback = verdict.question or verdict.feedback
                transition = f"running→blocked(attempts={task.attempts})"
                self._persist_snapshot()
                if verdict.question:
                    self.open_questions.append(f"{task.id} 需要信息：{verdict.question}")
                    if verdict.default:
                        self.question_defaults[task.id] = verdict.default
                    self._tell(f"? {task.id} 缺信息转 blocked：{verdict.question}"
                               + (f"（默认：{verdict.default}）" if verdict.default else ""))
                else:
                    self._tell(f"⛔ {task.id} 重试耗尽转 blocked：{verdict.feedback[:60]}")
                break

            log_note = ""
            if verdict.kind == "pass":
                log_note = f"槽位 {task.result_slot} 已写入"
            elif verdict.kind == "retryable":
                log_note = f"retryable → pending：{verdict.feedback[:80]}"
            elif verdict.kind == "blocked":
                log_note = verdict.question or verdict.feedback
            self.logs.append(RoundLog(
                round=rounds, task_id=task.id, action="generate",
                verdict=verdict.kind, progress=self.board.progress(),
                note=log_note, state_transition=transition,
            ))
            # N2：外层账本记录"有没有真的填到新槽位"，与 RoundLog 的事后轨迹分工。
            self.ledger.append(ProgressLog(
                step=rounds, task_id=task.id, action=task.execution_mode,
                evidence=f"{verdict.kind}｜{log_note[:80]}",
                made_progress=self.board.filled > filled_before,
            ))
            # 停滞判定：本轮没填槽位但提出了待回答问题 → 属于信息收集，不计停滞
            if self.board.filled > filled_before:
                self.stall_rounds = 0
            elif not (verdict.kind == "blocked" and verdict.question):
                self.stall_rounds += 1

        finished = {
            "slots_filled": "所有必需槽位已填",
            "all_terminal": "全部任务进入 done/blocked（blocked 交付时标注缺口）",
            "budget": f"达到轮数预算 {self.config.max_rounds}",
            "stall": f"连续 {self.config.stall_limit} 轮没有新槽位被填，停滞升级",
        }
        self.board.execution_context = self.global_constraints
        return LoopReport(
            board=self.board, logs=self.logs,
            finished_reason=reason,
            open_questions=self.open_questions,
            violations=list(self.violations),
            question_defaults=dict(self.question_defaults),
            summaries=dict(self.summaries),
        )


def invalidate_downstream(board: TaskBoard, slot: str, *,
                          include_self: bool = True) -> list[str]:
    """§4.8：上游结果变化 → 只失效依赖它的下游槽位，不重跑全部。

    L7 接线时上游刚写入新结果，需 ``include_self=False``：只失效下游，不擦掉
    当前任务刚提交的槽位。默认 True 保持旧 API 语义不变。
    """
    changed = {slot}   # 传播用：始终以变化的槽位为起点
    invalidated: list[str] = []
    changed_again = True
    while changed_again:
        changed_again = False
        for t in board.tasks:
            if any(d in changed for d in
                   [board.task(dep).result_slot for dep in t.depends_on]
                   ) and t.result_slot not in changed:
                changed.add(t.result_slot)
                changed_again = True
    for t in board.tasks:
        if not include_self and t.result_slot == slot:
            continue   # L7：上游新结果刚写入，只失效下游
        if t.result_slot in changed and (board.slots.get(t.result_slot) or t.status == "done"):
            if t.status == "done":
                t.status = "pending"
                t.attempts = 0
                invalidated.append(t.result_slot)
            board.slots[t.result_slot] = None
            board.summaries.pop(t.result_slot, None)
            t.review_note = ""
    return invalidated
