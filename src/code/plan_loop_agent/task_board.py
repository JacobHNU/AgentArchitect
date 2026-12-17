"""阶段 2：Plan → 任务——模型拆任务，程序建状态（notebook 13 §3）。

单独一次请求的理由（§3.1）：计划阶段只关心方向，拆任务阶段只关心
能否执行；程序在两次请求之间做校验与持久化。

模型只给 `deliverable / done_when / result_slot / 依赖`；ID、`pending`
初始状态、DAG 校验全部由程序完成（§3.4：模型负责"拆成什么"，
程序负责"现在到哪"）。校验门（§3.6）：DAG 无环、依赖存在、槽位
唯一、无组装任务、覆盖交付目标；边界类问题以警告清单返回供人工复核。
"""

from __future__ import annotations

import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from .contracts import (
    LENGTH_POLICY,
    AcceptanceItem,
    PlanContext,
    Task,
    TaskBoard,
    hit_in_negation_context,
)
from .requester import JsonRequester, OutputError, RequestError
from .review import review_conditions
from .templates import DocumentTemplate

SPLIT_SYSTEM = "你是任务拆分器，把计划书翻译成可逐项勾选的文档写作任务，只输出结构化结果。"

SPLIT_INSTRUCT = """读取计划书，把它翻译成一组**只产出文档内容**的写作任务。
拆任务的规则：
1. 任务共同覆盖计划书要求的最终文档；只保留完成最终文档所需的任务；
2. 一个任务只负责一个内容槽位（文档的一个部分，不为每个小标题建任务）；
3. 合并可以共同完成的内容；任务过大拆小、过小合并；
4. 没有组装任务——最终文档由程序按槽位组装；
5. 需要人员、外部系统或未来事件的动作，只以方案/清单的形式写进对应任务的交付内容，不得建成执行任务；
6. deliverable 只写一句话交付物描述（含建议字数范围），不写正文；
7. done_when 每条必须仅凭当前任务正文就能检查（不引用未来数据、外部系统状态）；
8. depends_on 用顺序编号引用其他任务：第 1 个任务即 T1，写 "T1"、"t1" 或 "1" 皆可；只引用更早的任务，不得成环；
9. result_slot 用简短的英文蛇形命名（全小写、下划线分隔），全板唯一；
10. 只拆分计划，不执行任务；正文将来也不得声称外部动作已完成；
11. 若输入给出【最终文档的固定槽位】，result_slot 必须从这个列表中逐一选取，**每个槽位恰好一个任务**：内容较多的部分，把全部要点写进该任务的 deliverable 与 done_when（可分条），不要建同槽位的第二个任务；
12. deliverable 不超过 200 字；done_when 可分多条，每条仅凭当前任务正文可检查；
13. done_when 只写正文可核对的条目：正例"正文包含上线后回滚预案一节"；反例"上线后确认率达到 70%"（把未来结果当论据，会被程序退回重拆）；不要写"不引用/不含上线后结果"这类声明；done_when 最多 6 条；
14. P1/N19：外部动作任务一律改写为"方案/建议"措辞，程序不接受以执行外部系统动作作为任务标题。"""

_SPLIT_SPEC: dict[str, tuple[Any, str, bool]] = {
    "tasks": (
        [dict],
        "任务列表：title / deliverable / done_when(list[str]) / result_slot / depends_on(list[str])"
        " / decision_ids(list[str]，负责落实的已确认决定 ID)"
        " / stage_id(str，可空，所属阶段编号) / requirement_ids(list[str]，负责落实的需求条款编号)"
        " / acceptance_items(list[{text, requirement_id, level(minimum|target),"
        " check_mode(prose|absence|numeric|manual)}]，逐条可检查的验收项)"
        " / input_refs(list[str]，本任务消费的上游槽位/工件名)",
        True,
    ),
    "not_applicable": (dict, "确认不适用的可选槽位及原因，以槽位键为 key", False),
}


class _SplitOutput(BaseModel):
    """模型输出：只有拆解内容，没有 id/状态（§3.4 程序补状态）。"""

    tasks: list[dict] = Field(min_length=1)
    not_applicable: dict[str, str] = Field(default_factory=dict)


class _DraftTask(BaseModel):
    title: str = Field(min_length=1)
    deliverable: str = Field(min_length=1, max_length=LENGTH_POLICY.deliverable_max)
    done_when: list[str] = Field(min_length=1)
    result_slot: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_]*$")
    depends_on: list[str] = Field(default_factory=list)
    # P1/D4：全部 opt-in，模型不填时保持 direct/direct 语义
    execution_mode: Literal["direct", "react"] = "direct"
    max_steps: int = Field(default=6, ge=1, le=20)
    budget_s: float = Field(default=120.0, gt=0.0)
    required: bool = True
    minimum_done_when: list[str] = Field(default_factory=list)
    target_done_when: list[str] = Field(default_factory=list)
    decision_ids: list[str] = Field(default_factory=list)
    # B1（§6.1）：阶段/条款/验收项/输入引用——全部 opt-in，模型不填保持旧行为
    stage_id: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    acceptance_items: list[AcceptanceItem] = Field(default_factory=list)
    input_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _granularity(self) -> "_DraftTask":
        # L9：粗粒度校验——done_when 太多说明任务过大；deliverable 上限由字段约束
        if len(self.done_when) > 6:
            raise ValueError(f"done_when 超过 6 条（任务过大，请重拆）: {self.title}")
        return self


ASSEMBLY_WORDS = ("组装", "合并文档", "汇编")
EXTERNAL_WORDS = ("接入", "上线", "执行试点", "跑试点", "发送", "部署")
# N18：程序可检查性的硬语义——这些词意味着"凭当前正文无法验收"。
NON_CHECKABLE_PATTERNS = (
    "未来数据", "上线后", "接入后", "发布后", "验收后", "试点后",
    "外部系统状态", "系统状态", "实时数据", "第三方系统", "明天", "下周",
    "实际运行", "用户反馈后",
)
MAX_DONE_WHEN = 6

# N18 修复轮（20261216_143049 自指死循环）：语义规则 → 形态判定。
# 语义规则"done_when 仅凭当前任务正文可检查"落地为三层分句判定，
# 替代裸子串硬拒（裸子串既误伤否定声明与"正文包含上线后回滚预案"这类
# 合法条目，又漏拦"试点确认率达到 70%"这类结果论据）。
_LEGAL_EXAMPLE = "正文包含上线后回滚预案一节"
_NEGATION_WORDS = ("无", "未", "没有", "不", "非", "勿", "别")
_CONTENT_REQUIREMENT_RE = re.compile(r"正文(?:包含|列出|写明|给出|覆盖|含|详述|说明)")
_RESULT_EVIDENCE_RE = re.compile(
    r"\d+\s*%|(?:确认率|留存|转化率|通过率|召回率|成功率|准确率|响应时间)[^，。；]{0,8}\d"
)
_PLANNED_THRESHOLD_RE = re.compile(r"目标|门槛|标准|判定依据|阈值|达标条件")
_CLAIMED_RESULT_RE = re.compile(r"已达|已超过|实际达到|实测达到|结果显示|数据表明")
_FUTURE_STAGE_WORDS = ("上线", "试点", "发布", "接入", "验收", "未来", "预期")


def _clauses(item: str):
    """把一条 done_when 切成分句（顿号不分句：「不含 A、B」是一个否定覆盖多项）。"""
    buf: list[str] = []
    for ch in item:
        if ch in "，。；\n":
            if buf:
                yield "".join(buf)
            buf = []
        else:
            buf.append(ch)
    if buf:
        yield "".join(buf)


def _check_done_when_items(items: list[str], task_label: str) -> None:
    """N18/L9：done_when 仅凭当前任务正文可检查——按分句做三层形态判定。

    1. 否定分句放行：「不含上线后结果」是合规声明，不是违规；
    2. 正文内容要求放行：「正文包含上线后回滚预案一节」可凭正文核对；
    3. 未来阶段词 + 结果数据共现，或 denylist 词命中且非否定非正文要求 → 拒。

    拒绝消息不回显违规分句原文（自指反馈：原文回显会教模型写出被禁词），
    只给命中词与合法形式示例。
    """
    if len(items) > MAX_DONE_WHEN:
        raise ValueError(f"{task_label} done_when 超过 {MAX_DONE_WHEN} 条（任务过大，请重拆）")
    for item in items:
        for clause in _clauses(item):
            if any(neg in clause for neg in _NEGATION_WORDS):
                continue  # 否定分句：「不含上线后结果」是合规声明
            result_evidence = (bool(_RESULT_EVIDENCE_RE.search(clause))
                               and any(w in clause for w in _FUTURE_STAGE_WORDS))
            content_required = bool(_CONTENT_REQUIREMENT_RE.search(clause))
            is_planned_threshold = (
                content_required and _PLANNED_THRESHOLD_RE.search(clause)
                and not _CLAIMED_RESULT_RE.search(clause)
            )
            if result_evidence and not is_planned_threshold:
                raise ValueError(
                    f"{task_label} done_when 不可检查（把未来阶段的结果数据当论据）"
                    f"——合法形式示例：{_LEGAL_EXAMPLE}"
                )
            hit = next((w for w in NON_CHECKABLE_PATTERNS if w in clause), "")
            if hit and not content_required:
                raise ValueError(
                    f"{task_label} done_when 不可检查（命中“{hit}”）"
                    f"——合法形式示例：{_LEGAL_EXAMPLE}；"
                    "不要引用未来结果数据，也不必写'不引用/不含'式声明"
                )


def _merge_same_slot(drafts: list[_DraftTask]) -> tuple[list[_DraftTask], list[str]]:
    """规则 6 的工程兜底：模型为同一槽位建了多个任务 → 自动合并（不拒绝）。

    复杂计划的某一部分（如"实现方案"含架构+里程碑）天然需要多点描述；
    合并标题、拼接交付描述与验收、并集依赖——槽位唯一不变。
    """
    issues: list[str] = []
    by_slot: dict[str, _DraftTask] = {}
    order: list[str] = []
    for d in drafts:
        base = by_slot.get(d.result_slot)
        if base is None:
            by_slot[d.result_slot] = d
            order.append(d.result_slot)
            continue
        merged = base.model_copy(update={
            "title": f"{base.title} + {d.title}",
            "deliverable": (base.deliverable + "；" + d.deliverable)[:400],
            "done_when": base.done_when + [x for x in d.done_when
                                           if x not in base.done_when],
            "depends_on": sorted(set(base.depends_on) | set(d.depends_on)),
            "decision_ids": list(dict.fromkeys([*base.decision_ids, *d.decision_ids])),
            # B1：新引用字段同槽合并取并集，防止覆盖检查在合并后误报缺失
            "stage_id": base.stage_id or d.stage_id,
            "requirement_ids": list(dict.fromkeys([*base.requirement_ids,
                                                   *d.requirement_ids])),
            "acceptance_items": [*base.acceptance_items, *d.acceptance_items],
            "input_refs": sorted(set(base.input_refs) | set(d.input_refs)),
        })
        by_slot[d.result_slot] = merged
        issues.append(f"同槽位任务已自动合并（规则 6）: {d.result_slot}")
    return [by_slot[s] for s in order], issues


def _resolve_dep(raw: Any, order_ids: list[str], slot_to_id: dict[str, str]) -> str | None:
    """依赖引用归一：模型给意图（编号/顺序号/槽位名），程序解析成任务 ID。"""
    s = str(raw).strip()
    if not s:
        return None
    for tid in order_ids:
        if s.upper() == tid.upper():
            return tid
    if s.isdigit():
        i = int(s)
        if 1 <= i <= len(order_ids):
            return order_ids[i - 1]
    m = re.fullmatch(r"[Tt](\d+)", s)
    if m:
        i = int(m.group(1))
        if 1 <= i <= len(order_ids):
            return order_ids[i - 1]
    if s in slot_to_id:
        return slot_to_id[s]
    if s.lower() in slot_to_id:
        return slot_to_id[s.lower()]
    return None


def overall_goal_from_plan(plan_document_text: str) -> str:
    """从计划书 markdown 提取总体目标：第一个小节的内容（§2.6 计划书首节即目标/范围）。"""
    lines = plan_document_text.splitlines()
    collected: list[str] = []
    in_first = False
    for line in lines:
        if line.startswith("## "):
            if in_first:
                break
            in_first = True
            continue
        if in_first and line.strip():
            collected.append(line.strip())
        elif in_first and collected:
            break
    return "；".join(collected)[:200]


def _validate_requirement_refs(drafts: list[_DraftTask], plan: PlanContext | None) -> None:
    """B1（§6.1）：程序校验条款/阶段引用并检查必需需求覆盖。

    仅 ``plan.requirements``/``plan.stages`` 非空时生效（旧路径零行为变化）。
    错误消息以 R/S 编号 + 合并前任务序号定位（与 SPLIT_INSTRUCT 规则 8 的
    编号口径一致，供模型按序号修正）；违规数据本体只以 ID 引用。
    """
    if plan is None or (not plan.requirements and not plan.stages):
        return
    req_ids = {r.id for r in plan.requirements}
    stage_ids = {s.id for s in plan.stages}
    covered: set[str] = set()
    for index, d in enumerate(drafts, start=1):
        label = f"T{index} {d.title[:24]}"
        for rid in d.requirement_ids:
            if rid not in req_ids:
                raise ValueError(f"{label} 引用未知需求 {rid}")
        if d.stage_id and d.stage_id not in stage_ids:
            raise ValueError(f"{label} 引用未知阶段 {d.stage_id}")
        covered.update(d.requirement_ids)
    for r in plan.requirements:
        if r.severity == "required" and r.status != "open" and r.id not in covered:
            raise ValueError(f"必需需求 {r.id} 无任务负责（{r.text[:40]}）")


def _assign_acceptance_ids(tasks: list[Task]) -> None:
    """B1（§4）：验收项按任务稳定编号（T3-A1…），程序分配，模型提议可为空。"""
    for task in tasks:
        for index, item in enumerate(task.acceptance_items, start=1):
            if not item.id:
                item.id = f"{task.id}-A{index}"


def _validate_board(drafts: list[_DraftTask], goal: str = "") -> tuple[TaskBoard, list[str]]:
    """§3.6 校验门：硬错误抛出，边界问题以警告返回。

    P1-2：依赖先用**合并前的原始编号**解析，再映射到合并后的任务 ID——
    否则同槽任务合并后编号整体前移，后续任务按原始编号写的依赖会被
    解析成自己（实测 ``RuntimeError: T3 依赖自身``）。
    """
    issues: list[str] = []
    # 合并前快照：原始编号 T1..Tn 与槽位
    orig_order_ids = [f"T{i}" for i in range(1, len(drafts) + 1)]
    orig_slots = [d.result_slot for d in drafts]
    orig_slot_to_id = {slot: oid for slot, oid in zip(orig_slots, orig_order_ids)}
    drafts, merged_notes = _merge_same_slot(drafts)
    issues.extend(merged_notes)
    tasks: list[Task] = []
    slots: set[str] = set()
    order_ids = [f"T{i}" for i in range(1, len(drafts) + 1)]
    # merge 前同槽的多个原始编号 → 合并后的同一个任务 ID
    orig_to_final: dict[str, str] = {}
    orig_by_slot: dict[str, list[str]] = {}
    for oid, slot in zip(orig_order_ids, orig_slots):
        orig_by_slot.setdefault(slot, []).append(oid)
    for d, tid in zip(drafts, order_ids):
        for oid in orig_by_slot.get(d.result_slot, []):
            orig_to_final[oid] = tid

    for i, (d, task_id) in enumerate(zip(drafts, order_ids), start=1):
        slots.add(d.result_slot)
        title = d.title
        if any(w in title or w in d.deliverable for w in ASSEMBLY_WORDS):
            raise ValueError(f"任务板里不应有组装任务（规则 7）: {title}")
        # N19：不再只警告——自动改写为"方案"措辞（一致口径：外部动作只写方案）
        for w in EXTERNAL_WORDS:
            if w in title:
                if "方案" not in title and "建议" not in title:
                    title = f"{title}（仅写方案，不执行）"
                issues.append(f"任务标题含外部动作词（规则 5/8）已改写为方案: {title}")
                break
        # N18/L9：done_when 程序可检查性 + 粒度；不过关抛 ValueError 走既有重试循环
        _check_done_when_items(d.done_when, task_id)
        members = orig_by_slot.get(d.result_slot, [])
        deps: list[str] = []
        for raw in d.depends_on:
            # 按合并前原始编号/槽位解析（模型写的是原始任务编号）
            resolved_orig = _resolve_dep(raw, orig_order_ids, orig_slot_to_id)
            if resolved_orig is None:
                raise ValueError(
                    f"{task_id} 依赖无法解析: {raw!r}"
                    f"（可用任务编号 T1..T{len(orig_order_ids)}、顺序号或槽位名）"
                )
            if resolved_orig == members[0] and len(members) == 1:
                # 未合并时的显式自依赖：仍按错误拒绝
                raise ValueError(f"{task_id} 依赖自身")
            final_dep = orig_to_final[resolved_orig]
            if final_dep == task_id:
                # 同槽合并引起的"自依赖"：合并后本就是一个任务，去掉并留痕
                note = f"{task_id} 依赖 {raw} 指向同槽合并后的自身，已去除自依赖"
                if note not in issues:
                    issues.append(note)
                continue
            if final_dep not in deps:
                deps.append(final_dep)
        tasks.append(Task(
            id=task_id, title=title, deliverable=d.deliverable,
            done_when=d.done_when, result_slot=d.result_slot,
            depends_on=deps, status="pending",
            execution_mode=d.execution_mode, max_steps=d.max_steps,
            budget_s=d.budget_s, required=d.required,
            minimum_done_when=list(d.minimum_done_when),
            target_done_when=list(d.target_done_when),
            decision_ids=d.decision_ids,
            stage_id=d.stage_id,
            requirement_ids=list(d.requirement_ids),
            acceptance_items=[a.model_copy(deep=True) for a in d.acceptance_items],
            input_refs=list(d.input_refs),
        ))

    # DAG 无环（§3.5：出现环 → 拆任务失败）；依赖存在性已在解析时保证
    done: set[str] = set()
    remaining = list(tasks)
    while remaining:
        ready = [t for t in remaining if all(dep in done for dep in t.depends_on)]
        if not ready:
            raise ValueError(f"任务依赖成环: {[t.id for t in remaining]}")
        for t in ready:
            done.add(t.id)
        remaining = [t for t in remaining if t.id not in done]

    board = TaskBoard(tasks=tasks, goal=goal)
    for t in tasks:
        board.slots.setdefault(t.result_slot, None)
    return board, issues


class SplitValidationError(RuntimeError):
    """B1（§6.1 第 4 条）：拆解失败携带可定位的结构化缺口。

    继承 RuntimeError——pipeline/demo 的既有 ``except (RuntimeError, ValueError)``
    捕获无需改动；``gaps`` 为空时等价旧行为。
    """

    def __init__(self, message: str, gaps: list[dict] | None = None) -> None:
        super().__init__(message)
        self.gaps: list[dict] = list(gaps or [])


def _check_measure_surface(board: TaskBoard, plan: PlanContext) -> list[dict]:
    """B1（§6.1 第 3 条）：数字字段已有结构化形式时程序检查精确值。

    confirmed 条款的 measure.value 必须在其负责任务的交付/验收/验收项文本中
    原样出现（数值 token 级核对）；含义与上下文仍由语义复核承担。
    """
    gaps: list[dict] = []
    for requirement in plan.requirements:
        if requirement.measure is None or requirement.measure.value is None \
                or requirement.status != "confirmed":
            continue
        value = requirement.measure.value
        token = str(int(value)) if float(value).is_integer() else str(value)
        # 词边界锚定：80 不得命中 800/1800/0.80（B1 审查修复——裸子串会漏报）
        token_re = re.compile(rf"(?<![\d.]){re.escape(token)}(?!\d)")
        owners = [t for t in board.tasks if requirement.id in t.requirement_ids]
        found = False
        for task in owners:
            surface = "\n".join([task.deliverable, *task.done_when,
                                 *[item.text for item in task.acceptance_items]])
            if token_re.search(surface) or (requirement.measure.unit
                                            and f"{token}{requirement.measure.unit}" in surface):
                found = True
                break
        if not found:
            gaps.append({"requirement_id": requirement.id,
                         "task_id": owners[0].id if owners else "",
                         "reason": "measure 未在任务中呈现"})
    return gaps


def _requirements_handoff_conditions(board: TaskBoard, plan: PlanContext) -> list[str]:
    """B1（§6.1 第 3 条）：逐条款构造复核条件（open 条款按待验证假设口径检查）。"""
    conditions: list[str] = []
    for requirement in plan.requirements:
        if requirement.status == "open":
            conditions.append(
                f"[{requirement.id}] 状态为 open 的条款不得写成已确认事实；"
                f"涉及它的任务须以待验证假设或待确认口径表达：{requirement.text}")
            continue
        body = f"[{requirement.id}]（{requirement.kind}）{requirement.text}"
        if requirement.measure is not None:
            details = []
            if requirement.measure.denominator:
                details.append(f"统计分母必须是「{requirement.measure.denominator}」")
            if requirement.measure.observation_point:
                details.append(f"计时起止必须是「{requirement.measure.observation_point}」")
            if requirement.measure.evidence_source:
                details.append(f"证据来源必须是「{requirement.measure.evidence_source}」")
            if details:
                body += "；" + "；".join(details)
        conditions.append(body + "；负责任务的交付与验收字段须原样保留上述口径")
    return conditions


def _check_board_handoff(board: TaskBoard, plan: PlanContext, requester: JsonRequester) -> list[str]:
    sections = []
    for task in board.tasks:
        conditions = "\n".join(f"- {item}" for item in task.done_when)
        sections.append(f"## {task.id} {task.title}\n交付：{task.deliverable}\n验收：\n{conditions}")
    checks = [
        "任务交付和验收条目保留原始需求与已确认答复中的目标对象、范围、硬约束和验收口径",
        "不得把未经确认的推断写成事实或强制验收条件",
    ]
    # B1（§6.1）：有结构化条款时逐条款复核（review_conditions 内部即结构化入口）
    if plan.requirements:
        checks = _requirements_handoff_conditions(board, plan) + checks
    return review_conditions(
        requester, "\n\n".join(sections),
        checks,
        context=(
            f"【原始需求】\n{plan.user_text}\n【已确认、假设和待确认事项】\n{plan.constraints()}\n"
            "逐项核对指标的阈值、单位、适用对象、计时起止和统计分母。原始口径有歧义时保留待确认。"
            "检查有没有凭空限定唯一归因、设定尚未确认的门槛，或在门槛待确认时要求给出达标结论。"
            "提议验证某个原因、请用户补充阈值或设计无法判定时的处理方式，均可作为方案建议。"
        ),
    )


def split_tasks(
    plan_document_text: str,
    requester: JsonRequester,
    *,
    required_slots: set[str] | None = None,
    slot_hints: dict[str, str] | None = None,
    max_attempts: int = 3,
    progress: Callable[[str], None] | None = None,
    goal: str = "",
    template: DocumentTemplate | None = None,
    plan: PlanContext | None = None,
    strict_review: bool = False,
    # B1 钩子（§6.1 第 4 条 / 第三批启用）：增量拆解的目标阶段与当前任务板
    target_stages: tuple[str, ...] | None = None,
    current_board: TaskBoard | None = None,
) -> tuple[TaskBoard, list[str]]:
    """计划书 → 任务板。返回 (任务板, 边界警告清单)。

    ``required_slots``：交付目标检查（§3.6 覆盖项）——这些槽位必须都
    有任务负责；词表同时写进请求（【最终文档的固定槽位】），模型在第
    一次尝试前就知道命名约束——可满足的校验规则不靠重试时才发现。
    ``slot_hints``：槽位 → 中文名对照（展示用）。
    ``goal``：总体目标元信息（从计划书提取），冗余写进任务板供单文件
    自描述；不传则自动取计划书首节。
    重试时把上一次的失败原因回填进 payload（不盲试）。
    """
    if plan is not None:
        if not plan.ready:
            raise ValueError("计划仍待确认，无法拆任务")
        if template is not None and template != plan.template:
            raise ValueError("计划模板与拆解模板不一致")
        template = plan.template
        strict_review = strict_review or plan.strict_review
    base_payload = f"【计划书】\n{plan_document_text}"
    if plan is not None and plan.user_text.strip():
        base_payload += (
            f"\n\n【原始需求】\n{plan.user_text}\n"
            "原始需求与已确认答复约束任务，计划正文中的方案建议仍按建议表达。"
            "不得把未证实的因果判断或前置条件写成已经确定的事实。"
        )
    if plan is not None and plan.constraints():
        base_payload += f"\n\n【已确认决定、假设和待确认事项】\n{plan.constraints()}"
    if template is not None:
        required_slots = template.required_keys
        slot_hints = template.titles
    if required_slots:
        hints = slot_hints or {s: s for s in required_slots}
        lines = "\n".join(f"- {key}（{heading}）" for key, heading in hints.items() if key in required_slots)
        base_payload += (f"\n\n【最终文档的固定槽位】\n"
                         f"result_slot 必须逐一使用以下名称，每个槽位至少一个任务负责：\n{lines}")
    if template is not None:
        base_payload += (
            f"\n\n【交付物模板】\n{template.model_dump_json()}\n"
            "只允许模板内的槽位，每个必填槽位恰有一个任务；可选章节只有在适用时才建任务。"
            "模板已有的验收条目将由程序附加。done_when 请列出本次原始需求和已确认决定特有的可核对条件。"
            "跨章节一致性由交付验收处理。单项条件可要求本章遵循指定上游规则，并在本章给出对应写法。"
        )
    decisions = {}
    if plan is not None and strict_review:
        seen_answers = set()
        for key, (question, answer) in zip(plan.decisions, plan.clarified.items()):
            normalized = " ".join(answer.split())
            if normalized and normalized not in seen_answers:
                decisions[key] = f"{question} → {answer}"
                seen_answers.add(normalized)
    if decisions:
        assignments = "\n".join(f"- {key}：{value}" for key, value in decisions.items())
        base_payload += (
            "\n\n【已确认决定与 ID】\n" + assignments
            + "\n在每项任务的 decision_ids 中列出该任务负责落实的决定。每个决定至少由一项必需任务负责。"
            "在实际交付或验收字段写出相关具体条件，编号仅供追溯。"
            "例如只影响整体格式的决定可分配给定义全局流程的章节。"
        )
    # B1（§6.1）：结构化需求条款与阶段工件分节（仅 plan 携带时追加；不改既有分节）
    if plan is not None and plan.requirements:
        req_lines = []
        for r in plan.requirements:
            measure = ""
            if r.measure is not None:
                parts = []
                if r.measure.value is not None:
                    parts.append(f"{r.measure.operator}{r.measure.value}{r.measure.unit}".strip())
                if r.measure.denominator:
                    parts.append(f"分母：{r.measure.denominator}")
                if r.measure.observation_point:
                    parts.append(f"计时点：{r.measure.observation_point}")
                if r.measure.evidence_source:
                    parts.append(f"证据来源：{r.measure.evidence_source}")
                measure = "（" + "，".join(parts) + "）" if parts else ""
            req_lines.append(f"- [{r.id}]（{r.kind}/{r.status}/{r.severity}）{r.text}{measure}"
                             + (f" 来源：{'、'.join(r.source_refs)}" if r.source_refs else ""))
        base_payload += ("\n\n【需求条款（来源编号）】\n" + "\n".join(req_lines)
                         + "\n每项任务在 requirement_ids 中列出它负责落实的条款编号；"
                           "必需且未标记 open 的条款至少要有一项任务负责，"
                           "条款中的阈值、单位、分母、计时点必须原样保留在任务的交付或验收字段里。")
    if plan is not None and plan.stages:
        stage_lines = [f"- [{s.id}] {s.purpose}（覆盖条款：{'、'.join(s.requirement_ids) or '无'}；"
                       f"预期工件：{'、'.join(s.expected_artifacts) or '未声明'}；"
                       f"前置：{'、'.join(s.depends_on) or '无'}）" for s in plan.stages]
        base_payload += ("\n\n【阶段与工件】\n" + "\n".join(stage_lines)
                         + "\n任务可用 stage_id 标注所属阶段；非首个阶段的任务应引用上游任务产出"
                           "（input_refs 写上游槽位名）。")

    last_error: Exception | None = None
    structured_gaps: list[dict] = []   # B1：可定位缺口（requirement_id/task_id/reason）
    payload = base_payload
    for attempt in range(1, max_attempts + 1):
        structured_gaps = []   # B1（审查修复）：只保留本轮缺口，避免与 last_error 错配
        requester.progress = progress
        if progress:
            progress(f"▶ 拆任务请求（第 {attempt}/{max_attempts} 次）…")
        try:
            out = requester.request(
                payload=payload,
                instruct=SPLIT_INSTRUCT,
                system=SPLIT_SYSTEM,
                spec=_SPLIT_SPEC,
                ensure=["tasks"],
                out_model=_SplitOutput,
            )
            drafts = [_DraftTask.model_validate(t) for t in out.tasks]
            if template is not None:
                template_dependencies = {section.key: section.depends_on for section in template.sections}
                for draft_task in drafts:
                    for dependency in template_dependencies.get(draft_task.result_slot, ()):
                        if dependency not in draft_task.depends_on:
                            draft_task.depends_on.append(dependency)
            board, issues = _validate_board(drafts, goal=goal or overall_goal_from_plan(plan_document_text))
            _validate_requirement_refs(drafts, plan)
            # B1（§6.1 第 3 条）：measure 数值程序核对——精确值必须呈现在负责任务中
            measure_gaps = _check_measure_surface(board, plan) if plan is not None else []
            if measure_gaps:
                structured_gaps = measure_gaps
                raise ValueError("条款数值未呈现: " + "、".join(
                    f"{g['requirement_id']}@{g['task_id'] or '?'}" for g in measure_gaps))
            if required_slots:
                covered = {t.result_slot for t in board.tasks}
                missing = required_slots - covered
                if missing:
                    raise ValueError(f"任务未覆盖交付目标槽位: {sorted(missing)}（规则 3）")
            if template is not None:
                sections = {section.key: section for section in template.sections}
                outside = set(board.slots) - sections.keys()
                if outside:
                    raise ValueError(f"任务使用了模板外的槽位：{sorted(outside)}")
                optional_unused = set(sections) - template.required_keys - board.slots.keys()
                invalid_omissions = set(out.not_applicable) - optional_unused
                if invalid_omissions:
                    raise ValueError(f"只允许省略没有任务的可选槽位：{sorted(invalid_omissions)}")
                board.not_applicable = {key: reason for key, reason in out.not_applicable.items() if reason.strip()}
                if decisions:
                    assigned = {key for task in board.tasks if task.result_slot in template.required_keys
                                for key in task.decision_ids}
                    unknown = {key for task in board.tasks for key in task.decision_ids} - decisions.keys()
                    missing_decisions = decisions.keys() - assigned
                    if unknown or missing_decisions:
                        raise ValueError(f"决定分配未通过（未覆盖 {sorted(missing_decisions)}，未知 {sorted(unknown)}）")
                if strict_review and plan is not None and (plan.user_text.strip() or decisions):
                    gaps = _check_board_handoff(board, plan, requester)
                    if gaps:
                        # B1：以 ID 引用收集结构化缺口（[Rxx] 前缀），重试消息不回显任务原文
                        structured_gaps = [
                            {"requirement_id": g[1:g.index("]")], "task_id": "",
                             "reason": g[:120]}
                            for g in gaps if g.startswith("[R") and "]" in g] or structured_gaps
                        raise ValueError("任务未忠实落实计划，逐条修订：" + "、".join(gaps))
                for task in board.tasks:
                    section = sections[task.result_slot]
                    task.required = section.required
                    task.min_chars = section.min_chars
                    task.max_chars = section.max_chars
                    task.review_with_evidence = strict_review or bool(
                        section.minimum_done_when or section.target_done_when
                    )
                    if task.review_with_evidence:
                        targets = list(section.target_done_when) + task.target_done_when
                        minimum = task.minimum_done_when or [
                            criterion for criterion in task.done_when if criterion not in targets
                        ]
                        task.minimum_done_when = list(dict.fromkeys([*section.minimum_done_when, *minimum]))
                        task.minimum_done_when.extend(
                            f"本节涉及的条款遵守已确认决定 {key}：{decisions[key]}"
                            for key in dict.fromkeys(task.decision_ids) if key in decisions
                        )
                        task.target_done_when = [
                            criterion for criterion in dict.fromkeys(targets)
                            if criterion not in task.minimum_done_when
                        ]
                board.template = template
                board.plan = plan
                board.strict_review = strict_review
            _assign_acceptance_ids(board.tasks)
            if progress:
                progress(f"✓ 校验门通过：{len(board.tasks)} 个任务，槽位唯一、依赖成链")
            return board, issues
        except RequestError as exc:
            if not exc.retryable:
                raise
            last_error = exc
            if progress and attempt < max_attempts:
                progress(f"↻ 拆任务请求遇到暂时故障，重试（{attempt}/{max_attempts}）")
        except (OutputError, ValidationError, ValueError) as exc:
            last_error = exc
            if progress:
                progress(f"✗ 未过校验门：{str(exc)[:120]} → 带原因重试")
            # C（切断自指）：重试 payload 教合法形式，不回显违规条目原文——
            # 回显原文会教模型写出含被禁词的措辞（实测 20261216_143049 三连败）。
            payload = base_payload + (
                f"\n\n【上一次尝试未通过校验，请修正后重新输出】\n{str(exc)[:300]}\n"
                f"done_when 合法形式示例：{_LEGAL_EXAMPLE}"
                "（只写正文可核对的内容；不要引用未来结果数据，也不要写'不引用/不含'式声明）"
            )
    raise SplitValidationError(
        f"拆任务在 {max_attempts} 次尝试后仍未通过校验门: {last_error}",
        gaps=structured_gaps,
    )
