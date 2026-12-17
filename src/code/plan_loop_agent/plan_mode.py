"""阶段 1：Plan 模式——先补信息，再写计划（notebook 13 §2）。

不是一个固定问卷，而是循环（§2.5）：

    生成/完善计划草稿 → 选出 ≤3 个高影响缺口 → ask_user 逐项填答
      → 更新已知/假设 → 重新判断：信息够了吗？
          ├─ 不够：进入下一轮
          └─ 够了：输出自然语言计划书

P1（D5）新增：
- N12 ``should_plan`` 五条判定 + "信息充分直接生成"对照路径；
- N13 ``rank_gaps`` 按 score=impact×uncertainty 截取前 3；
- N14 ``InfoFrame`` 会话落盘/恢复，恢复后续跑不重复追问；
- N17 计划书确认门（confirm/modify/stop），默认 None 保持 P0 行为；
- L1 优先级冲突缺口标"必须问用户"，L3 问题卡带 why。

停止条件：is_plan_completed=true（还需确认门）/ 轮数上限（保存可续写的计划）/
无可问缺口。产出是"行动规划"——只有计划书与信息框架，没有任务板。
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import Any, Callable


from .contracts import (
    INFO_DIMENSIONS,
    INFO_DIMENSION_LABELS,
    AnswerSource,
    AskUserItem,
    BoardDocument,
    Gap,
    InfoFrame,
    PendingGap,
    PlanContext,
    PlanConfirmResult,
    PlanDraft,
    PlanRoundOutput,
    PlanStage,
    Requirement,
    RequirementMeasure,
    RequirementOp,
    Suggestion,
    StageOp,
    dimension_for_question,
    normalize_confirm,
)
from .requester import OutputError, RequestError
from .review import review_conditions
from .storage import atomic_write_json
from .templates import DocumentTemplate

PLAN_SYSTEM = "你是需求澄清与计划撰写的推进者，只输出结构化结果，不执行任何外部动作。"

PLAN_INSTRUCT = """读取用户输入，按六标题结构增量完善计划草稿。
规则：
1. edit_plan_draft_ops 只写变化：add/edit/remove；content 为 {主题: 细节}，通常 1–4 个主题；先判断信息是否足够；不足时用 ask_user 一次问最要紧的三件事（最多 3 题，每题只问一件事）；
2. 缺口按【影响 × 不确定性】排序：优先问不同答案会改变目标人群、交付范围、执行边界或验收门槛的决定。why 写出会改变计划的具体部分；每题给 1–3 个建议，至多一个 recommand=true；
3. 优先级互相冲突的缺口必须问用户，不得自行取舍；问题卡 why 写明"为什么必须问"；
4. 已出现在【已澄清】或【已按假设收口】里的信息直接引用，不要换措辞重复追问；
5. 需要人员、外部系统或未来事件的动作只写成方案/清单，不能写成已执行；
6. deliverable 写清楚交付物与验收标准；done_when 必须仅凭正文可检查。模板已选时直接按模板交付。让计划提出具体实施办法和分工；如果某个执行条件可以在开始前验证，写成前置检查和未满足时的处理，只有它会改变当前交付范围或验收口径时才追问；
7. 计划覆盖目标/范围/写与不写/步骤/验收/风险与开放问题六部分。把用户答复写进相关条款，保留选定对象、明确数字和排除项，验收写成可核对的结果；
8. is_plan_completed=true 只是"模型提议完成"，还需用户确认门签字才能拆任务。"""

PLAN_SPEC: dict[str, tuple[Any, str, bool]] = {
    "edit_plan_draft_ops": ([dict], "增量编辑：action/target_id/content（content 是 {主题: 细节}，1–4 个主题）", True),
    "is_plan_completed": ("bool", "模型是否提议计划已完成（不拥有终局权）", True),
    "ask_user": ([dict], "最多 3 题；完成时为空数组", True),
    # B1（§5 开篇）：需求/阶段变更提议——可选键，旧输出不含时照常通过
    "requirement_ops": ([dict], "需求条款提议：action(add|update|confirm|assume)/id/text/kind"
                                "(goal|scope|deliverable|constraint|acceptance)/status"
                                "(confirmed|assumed|open)/severity(required|optional)"
                                "/measure{operator,value,unit,numerator,denominator,"
                                "observation_point,evidence_source}/source_refs/field/field_value；"
                                "id 由程序分配——add 可带期望 R 编号（无冲突则采纳，供同轮"
                                "ask_user 的 requirement_id 交叉引用），冲突时程序重排", False),
    "stage_ops": ([dict], "阶段提议：action(add|update)/id/purpose/requirement_ids"
                          "/depends_on/expected_artifacts/exit_criteria；"
                          "add 可带期望 S 编号（无冲突则采纳）", False),
}

ASK_USER_SPEC_NOTE = (
    "ask_user 每项为 {question: str, suggestion: [{suggest_answer: str, "
    "suggest_reason: str, recommand: bool}], why: str}，每题建议 1–3 个、至多一个 recommand=true"
)

AnswersProvider = Callable[[list[AskUserItem]], dict[str, str]]
ConfirmProvider = Callable[[str, PlanDraft], PlanConfirmResult | str]

# N16（P0/F5）：六标题模板（设计稿列出的六个标题）。
PLAN_SECTIONS: tuple[str, ...] = (
    "目标", "范围", "写与不写", "步骤", "验收", "风险与开放问题",
)

_SECTION_TOPIC_HINTS: dict[str, tuple[str, ...]] = {
    "目标": ("目标", "目的", "愿景", "为什么要做"),
    "范围": ("范围", "边界", "场景", "适用", "对象"),
    "写与不写": ("写与不写", "不写", "排除", "不做", "取舍"),
    "步骤": ("步骤", "议程", "流程", "阶段", "里程碑", "安排", "计划"),
    "验收": ("验收", "完成标准", "判定", "检查", "标准"),
    "风险与开放问题": ("风险", "开放问题", "假设", "待确认", "依赖"),
}

# N14：信息框架落盘目录（与 pipeline.OUTPUT_DIR 同根，避免多处散落）。
FRAME_DIR = Path("outputs/plan_loop_agent/_frames")

# N13：影响权重（0–3）与不确定性（known/unknown/assumption）。
_DIM_IMPACT: dict[str, float] = {
    "goal": 3.0, "scope": 2.5, "users": 1.5, "constraints": 2.5,
    "deliverable": 2.5, "acceptance": 3.0, "dependencies": 2.0, "risks": 1.0,
}
_UNCERTAINTY: dict[str, float] = {
    "known": 0.0, "unknown": 1.0, "assumption": 0.4,
}


def _section_for_topic(topic: str) -> str:
    """把一个草稿主题归到六标题模板中的某一段（兼容旧 draft，不抛错）。"""
    if topic in PLAN_SECTIONS:
        return topic
    for section, hints in _SECTION_TOPIC_HINTS.items():
        if any(hint in topic for hint in hints):
            return section
    return "步骤"


def _sections_for_topic(topic: str) -> tuple[str, ...]:
    # 模型可能返回「目标与范围」这样的合并主题。渲染和完成态检查共享归类。
    parts = [part.strip() for part in re.split(r"[与和、/]", topic)]
    if len(parts) > 1 and all(part in PLAN_SECTIONS for part in parts):
        return tuple(dict.fromkeys(parts))
    return (_section_for_topic(topic),)


def render_plan_document(draft: PlanDraft, title: str = "执行计划") -> str:
    """§2.6 / N16：把草稿渲染成六标题计划书（可读、可评审）。"""
    buckets: dict[str, list[str]] = {section: [] for section in PLAN_SECTIONS}
    for _plan_id, content in draft.entries.items():
        for topic, detail in content.items():
            for section in _sections_for_topic(topic):
                entry = f"- {topic}：{detail}" if topic != section else f"- {detail}"
                buckets[section].append(entry)
    lines = [f"# 计划：{title}", ""]
    for section in PLAN_SECTIONS:
        lines += [f"## {section}", ""]
        lines += buckets[section] or ["（暂无明确内容，按最小范围假设推进）"]
        lines.append("")
    if draft.rejected_ops:
        lines += ["## 未采纳的修改", ""]
        lines += [f"- {r}" for r in draft.rejected_ops]
        lines.append("")
    return "\n".join(lines)


def rank_gaps(frame: InfoFrame, *, limit: int = 3) -> list[Gap]:
    """N13：按 score=impact×uncertainty 降序排序，程序截取前 3。"""
    gaps: list[Gap] = []
    for dim in INFO_DIMENSIONS:
        field = frame.fields[dim]
        if field.status == "known":
            continue
        label = INFO_DIMENSION_LABELS[dim]
        why = field.why or f"{label}仍未确定，会影响计划可执行性"
        must_ask = any(word in (why + field.value) for word in ("优先", "冲突", "矛盾"))
        gaps.append(Gap(
            dimension=dim,
            question=f"请确认{label}：{field.value or '目前未知'}",
            impact=_DIM_IMPACT[dim],
            uncertainty=_UNCERTAINTY[field.status],
            why=why,
            must_ask=must_ask,
        ))
    gaps.sort(key=lambda g: (-g.score, INFO_DIMENSIONS.index(g.dimension)))
    return gaps[:limit]


def plan_round_budget(frame: InfoFrame, template: DocumentTemplate | None = None) -> int:
    """Reserve a drafting round and a consolidation round, with room for open decisions."""
    important_gaps = sum(gap.score >= 2 or gap.must_ask for gap in rank_gaps(frame))
    linked_sections = bool(template and (
        template.integration_checks or any(section.depends_on for section in template.sections)
    ))
    return 2 + important_gaps + int(linked_sections)


SESSION_ROUND_CAP = 8   # B1（§5.5）：自适应预算重估的全会话上限


def next_requirement_id(requirements) -> str:
    max_seen = 0
    for r in requirements:
        m = re.fullmatch(r"R(\d+)", r.id)
        if m:
            max_seen = max(max_seen, int(m.group(1)))
    return f"R{max_seen + 1}"


def next_stage_id(stages) -> str:
    max_seen = 0
    for s in stages:
        m = re.fullmatch(r"S(\d+)", s.id)
        if m:
            max_seen = max(max_seen, int(m.group(1)))
    return f"S{max_seen + 1}"


def _coerce_measure_value(text: str) -> float | None:
    """B1：把答复/提议里的数值文本解析为 float；不可解析返回 None。"""
    cleaned = re.sub(r"[^\d.\-]", "", str(text))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def apply_requirement_ops(requirements, ops, *, user_confirmed: bool):
    """B1（§5.2）：程序检查目标与字段，应用有效项，保留被拒项的具体原因。

    add 一律由程序分配 R 编号（可采纳无冲突的期望编号）；status 判定：
    source_refs 含 user_text/material: → confirmed（原文明确条款可直接确认），
    显式 open → open（登记未解决条款），否则 assumed（模型推导默认假设）。
    confirm 动作必须 user_confirmed=True 才提升。
    返回 (applied, rejections, touched_ids)——touched 为本轮**成功应用**的非
    add op 的条款 id 集合（精确匹配，调用方据此清除对应 pending_gaps）。
    """
    applied: list[str] = []
    rejections: list[str] = []
    touched: set[str] = set()
    by_id = {r.id: r for r in requirements}
    used_ids = set(by_id)
    for op in ops:
        try:
            if op.action == "add":
                # 状态判定：原文/材料来源 → confirmed（原文明确条款可直接确认）；
                # 模型标记 open → open（可登记未解决条款）；其余 → assumed（模型不可自封 confirmed）
                if any(ref.startswith(("user_text", "material:")) for ref in op.source_refs):
                    status = "confirmed"
                elif op.status == "open":
                    status = "open"
                else:
                    status = "assumed"
                # B1：add 可带期望 R 编号（同轮 ask 卡/阶段可交叉引用）；冲突或非法时程序重排
                proposed = op.id.strip()
                if re.fullmatch(r"R\d+", proposed) and proposed not in used_ids:
                    rid = proposed
                else:
                    rid = next_requirement_id(requirements)
                used_ids.add(rid)
                requirement = Requirement(
                    id=rid, text=op.text.strip(),
                    kind=op.kind or "constraint", status=status,
                    severity=op.severity or "required",
                    source_refs=list(op.source_refs),
                    measure=op.measure.model_copy(deep=True) if op.measure else None,
                )
                requirements.append(requirement)
                applied.append(f"需求 {requirement.id} 已登记（{status}）")
                continue
            requirement = by_id.get(op.id)
            if requirement is None:
                rejections.append(f"{op.action} 引用未知需求 {op.id}")
                continue
            if op.action == "confirm":
                if not user_confirmed:
                    rejections.append(f"需求 {op.id} 确认被拒：需用户明确确认后才能提升")
                    continue
                requirement.status = "confirmed"
                applied.append(f"需求 {op.id} 已确认")
                touched.add(op.id)
            elif op.action == "assume":
                requirement.status = "assumed"
                applied.append(f"需求 {op.id} 已按假设收口")
                touched.add(op.id)
            elif op.field:
                if op.field.startswith("measure."):
                    attr = op.field.removeprefix("measure.")
                    if requirement.measure is None:
                        requirement.measure = RequirementMeasure()
                    if attr == "value":
                        parsed = _coerce_measure_value(op.field_value)
                        if parsed is None:
                            rejections.append(
                                f"需求 {op.id}.measure.value 需为数字，无法解析："
                                f"{op.field_value[:20]}")
                            continue
                        requirement.measure.value = parsed
                    else:
                        setattr(requirement.measure, attr, op.field_value)
                elif op.field == "text":
                    requirement.text = op.field_value or requirement.text
                else:
                    rejections.append(f"需求 {op.id} 未知字段 {op.field}")
                    continue
                applied.append(f"需求 {op.id}.{op.field} 已回填")
                touched.add(op.id)
            else:
                if op.text:
                    requirement.text = op.text
                if op.kind is not None:
                    requirement.kind = op.kind
                if op.severity is not None:
                    requirement.severity = op.severity
                if op.measure is not None:
                    requirement.measure = op.measure.model_copy(deep=True)
                if op.source_refs:
                    requirement.source_refs = list(dict.fromkeys(
                        [*requirement.source_refs, *op.source_refs]))
                applied.append(f"需求 {op.id} 已更新")
                touched.add(op.id)
        except (ValueError, AttributeError) as exc:
            rejections.append(f"需求提议未应用（{op.action} {op.id}）：{exc}")
    return applied, rejections, touched


def apply_stage_ops(stages, ops):
    """B1（§5.2）：阶段提议应用——add 程序分配 S 编号，update 校验引用。"""
    applied: list[str] = []
    rejections: list[str] = []
    by_id = {s.id: s for s in stages}
    used_ids = set(by_id)
    for op in ops:
        if op.action == "add":
            # B1：add 可带期望 S 编号；冲突或非法时程序重排
            proposed = op.id.strip()
            if re.fullmatch(r"S\d+", proposed) and proposed not in used_ids:
                sid = proposed
            else:
                sid = next_stage_id(stages)
            used_ids.add(sid)
            stage = PlanStage(
                id=sid, purpose=op.purpose.strip(),
                requirement_ids=list(op.requirement_ids),
                depends_on=list(op.depends_on),
                expected_artifacts=list(op.expected_artifacts),
                exit_criteria=list(op.exit_criteria),
            )
            stages.append(stage)
            applied.append(f"阶段 {stage.id} 已登记")
            continue
        stage = by_id.get(op.id)
        if stage is None:
            rejections.append(f"{op.action} 引用未知阶段 {op.id}")
            continue
        if op.purpose:
            stage.purpose = op.purpose
        if op.requirement_ids:
            stage.requirement_ids = list(op.requirement_ids)
        if op.depends_on:
            stage.depends_on = list(op.depends_on)
        if op.expected_artifacts:
            stage.expected_artifacts = list(op.expected_artifacts)
        if op.exit_criteria:
            stage.exit_criteria = list(op.exit_criteria)
        applied.append(f"阶段 {op.id} 已更新")
    return applied, rejections


def readiness_issues(*, draft: PlanDraft, requirements=(), stages=(),
                     pending_gaps=(), unanswered_critical=frozenset()) -> list[str]:
    """B1 独立准备度检查（§5.4）：目标/范围/验收覆盖 + 关键问题 + 条款责任阶段
    + 阶段引用有效性 + 待补字段。

    ``requirements/stages/pending_gaps`` 为空时输出与旧 ``_readiness_gaps`` 逐字相同。
    """
    sections = {section for entry in draft.entries.values() for topic in entry
                for section in _sections_for_topic(topic)}
    issues = [f"计划需要明确{section}" for section in ("目标", "范围", "验收")
              if section not in sections]
    issues.extend(f"关键问题待回答：{question}" for question in sorted(unanswered_critical))
    req_ids = {r.id for r in requirements}
    stage_ids = {s.id for s in stages}
    covered: set[str] = set()
    for stage in stages:
        covered.update(stage.requirement_ids)
        for dep in stage.depends_on:
            if dep not in stage_ids:
                issues.append(f"阶段 {stage.id} 依赖未知阶段：{dep}")
        for rid in stage.requirement_ids:
            if rid not in req_ids:
                issues.append(f"阶段 {stage.id} 引用未知需求 {rid}")
    for r in requirements:
        if r.severity == "required" and r.status != "open" and r.id not in covered:
            issues.append(f"需求 {r.id} 缺少责任阶段")
    issues.extend(
        f"待补字段：{g.requirement_id}.{g.field}" + (f"（影响 {g.blocks}）" if g.blocks else "")
        for g in pending_gaps
    )
    return list(dict.fromkeys(issues))


def should_plan_reasons(user_text: str, frame: InfoFrame) -> tuple[bool, list[str]]:
    """N12 五条判定：返回 (是否需要 Plan, 命中原因列表)。

    五条：需求多解 / 高影响缺口 / 关键约束未知 / 依赖外部系统 / 信息不足以定验收。
    任一命中即进 Plan；全不命中才走"直接生成"对照路径。
    """
    reasons: list[str] = []
    text = user_text or ""

    # ① 需求多解：出现"或者/任选/看情况"等未收敛措辞
    if any(w in text for w in ("或者", "或是", "任选", "多种", "看情况", "A/B", "a/b", "二者")):
        reasons.append("需求多解：同一处存在多种可能解释")

    # ② 高影响缺口：前 3 缺口里 score ≥ 2.0（3×未知 或 2.5×未知）
    high = [g for g in rank_gaps(frame) if g.score >= 2.0]
    if high:
        reasons.append("高影响缺口：" + "、".join(INFO_DIMENSION_LABELS[g.dimension] for g in high))

    # ③ 关键约束未知
    critical = ("constraints", "deliverable", "scope")
    unknown_critical = [d for d in critical if frame.fields[d].status != "known"]
    if unknown_critical:
        reasons.append("关键约束未知：" + "、".join(INFO_DIMENSION_LABELS[d] for d in unknown_critical))

    # ④ 依赖外部系统且细节未定
    if frame.fields["dependencies"].status != "known" and any(
        w in text for w in ("系统", "接口", "第三方", "平台", "对接")
    ):
        reasons.append("依赖外部系统：接口/责任边界尚未确认")

    # ⑤ 信息不足以定验收：验收维度未知**且**原文没有可检查的验收措辞才判缺失
    # （P2-6：旧「或」条件让不含这些词即触发，"信息充分→直接生成"对照路径不可达）
    acceptance = frame.fields["acceptance"]
    if acceptance.status != "known" and not any(
        w in text for w in ("验收", "完成标准", "判定", "至少", "不超过", "包含")
    ):
        reasons.append("信息不足以定验收：缺少可检查的完成标准")

    return bool(reasons), reasons


def should_plan(user_text: str, frame: InfoFrame) -> bool:
    """N12：只需要布尔判定时用这个入口；原因见 ``should_plan_reasons``。"""
    return should_plan_reasons(user_text, frame)[0]


def direct_generate(
    user_text: str,
    *,
    title: str = "产品设计文档",
    template: Any = None,
) -> BoardDocument:
    """信息充分时的对照路径：跳过 Plan/拆任务/Loop，直接产出可读文档。

    ``template`` 为 D12–D13 预留；本轮不解析模板，只保证非空、可审计。
    """
    del template  # 显式预留参数，避免误用
    body = user_text.strip() or "（用户输入为空）"
    document = "\n".join([
        f"# {title}（直接生成：信息充分）", "",
        "## 目标与范围", body, "",
        "## 交付与验收", "按用户已给出的验收标准执行；未提及的外部动作只写方案，不声称已执行。", "",
    ])
    return BoardDocument(document=document, quality="full", gaps=[], slots=["direct"])


def frame_path(session_id: str, base_dir: Path | None = None) -> Path:
    """N14：落盘路径 ``outputs/plan_loop_agent/_frames/<session_id>.json``。"""
    return (base_dir or FRAME_DIR) / f"{session_id}.json"


def save_frame(
    session_id: str,
    frame: InfoFrame,
    *,
    base_dir: Path | None = None,
) -> Path:
    """写信息框架；目录不存在时创建（只在显式调用时落盘）。B1：原子写。"""
    path = frame_path(session_id, base_dir)
    atomic_write_json(path, frame.model_dump_json(indent=2))
    return path


def load_frame(session_id: str, *, base_dir: Path | None = None) -> InfoFrame | None:
    """读信息框架；不存在或损坏时返回 None（程序按新会话处理）。"""
    path = frame_path(session_id, base_dir)
    if not path.exists():
        return None
    try:
        return InfoFrame.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, TypeError):
        return None


class PlanModeSession:
    """Plan 模式会话：持有澄清信息与计划草稿（§5.2：状态由程序持久化）。"""

    def __init__(
        self,
        user_text: str,
        requester: Any,
        *,
        title: str = "执行计划",
        max_rounds: int | None = None,
        progress: Callable[[str], None] | None = None,
        frame: InfoFrame | None = None,
        template: DocumentTemplate | None = None,
        strict_completion: bool = False,
        resume: PlanContext | None = None,
    ) -> None:
        self.user_text = user_text
        self.requester = requester
        self.title = title
        self.progress = progress
        self.frame = (resume.frame.model_copy(deep=True) if resume and resume.frame
                      else frame or InfoFrame.from_text(user_text))
        if template and strict_completion:
            headings = "、".join(template.titles.values())
            self.frame.mark("deliverable", "known", f"本次交付《{template.name}》，章节为{headings}", source="user")
        if template and template.reader_facing:
            headings = "、".join(template.titles.values())
            self.frame.mark("scope", "known", f"按原文指定章节交付：{headings}", source="user")
            self.frame.mark("deliverable", "known", f"供读者直接使用的成品：{headings}", source="user")
            self.frame.mark("acceptance", "known", "采用原文的要求、篇幅与章节顺序", source="user")
        if max_rounds is not None and max_rounds < 1:
            raise ValueError("Plan 请求轮数至少为 1")
        self.max_rounds = max_rounds if max_rounds is not None else plan_round_budget(self.frame, template)
        self.adaptive_budget = max_rounds is None
        self.template = template
        self.strict_completion = strict_completion
        self.draft = resume.draft.model_copy(deep=True) if resume else PlanDraft()
        self.clarified = dict(resume.clarified) if resume else {}
        self.assumptions = list(resume.assumptions) if resume else []
        self.warnings: list[str] = []         # 非致命告警（如单轮 ops 超限截断）
        self.rounds: list[PlanRoundOutput] = []
        self.completed = False
        self.confirmation = "pending"         # pending / confirm / modify / stop
        self.plan_document = ""
        self.open_items: list[str] = []
        open_items = resume.open_items if resume else []
        self.corrections = [item for item in open_items if not item.startswith("关键问题待回答：")]
        self.modify_note = ""
        self.failure_reason = ""
        self.budget_exhausted = False
        self.answers_pending = bool(resume and resume.answers_pending)
        self.had_rejected_ops = bool(resume and resume.draft.rejected_ops)
        # B1（§4/§6.2）：结构化条款注册表与计划版本（resume 透传，防止续跑静默丢字段）
        self.revision = resume.revision if resume else 1
        self.requirements = ([r.model_copy(deep=True) for r in resume.requirements]
                             if resume else [])
        self.stages = ([s.model_copy(deep=True) for s in resume.stages] if resume else [])
        self.pending_gaps = ([g.model_copy(deep=True) for g in resume.pending_gaps]
                             if resume else [])
        self.answer_sources = ([a.model_copy(deep=True) for a in resume.answer_sources]
                               if resume else [])
        self.ask_repeat_counts: dict[str, int] = {}   # B1：同问题连续无新答复计数
        self.unanswered_critical = {
            item.removeprefix("关键问题待回答：") for item in open_items if item.startswith("关键问题待回答：")
        }
        if template and template.reader_facing:
            self.unanswered_critical = {
                question for question in self.unanswered_critical
                if dimension_for_question(question) not in {"scope", "deliverable", "acceptance"}
            }

    def _tell(self, msg: str) -> None:
        if self.progress:
            self.progress(msg)

    def save_frame(self, session_id: str, *, base_dir: Path | None = None) -> Path:
        """N14：把当前信息框架写到会话文件。"""
        return save_frame(session_id, self.frame, base_dir=base_dir)

    def load_frame(self, session_id: str, *, base_dir: Path | None = None) -> InfoFrame | None:
        """N14：从会话文件恢复框架；恢复后 payload 不再追问已知项。"""
        frame = load_frame(session_id, base_dir=base_dir)
        if frame is not None:
            self.frame = frame
        return frame

    def _payload(self) -> str:
        # N15：已回答/已按假设收口的信息必须回注，否则下一轮会换措辞重复追问。
        clarified = self.clarified or "（尚无）"
        assumed = self.assumptions or "（尚无）"
        gaps = rank_gaps(self.frame)
        gap_lines = "\n".join(
            f"- {INFO_DIMENSION_LABELS[g.dimension]} score={g.score} "
            f"{'【必须问用户】' if g.must_ask else ''}{g.why}"
            for g in gaps
        ) or "（无显著缺口）"
        lines = [
            f"user_input：{self.user_text}",
            f"clarified_info：{clarified}（已澄清，直接引用，不要再问）",
            f"assumptions：{assumed}（已按假设收口，不要再问，也不要换措辞确认）",
            f"info_frame：\n{self.frame.summary()}",
            f"top_gaps（程序初筛，原文已有明确答案时可忽略）：\n{gap_lines}",
            "仅在缺失决定确实改变交付内容、事实或关键验收时追问。固定章节、已提供事实和明确的范围直接沿用。"
            "用户要求读者可直接使用的简短成品时，保留必要信息，省去内部流程和自评说明。信息已足够时完成计划。",
            f"current_plan_draft：{self.draft.to_text() or '（尚无，第一轮）'}",
            f"已有计划 ID：{', '.join(self.draft.entries) or '（无）'}。更新已有 ID 使用 edit。",
            f"ask_user 格式说明：{ASK_USER_SPEC_NOTE}",
        ]
        if self.template:
            lines.append(f"交付物模板（按章节职责和验收澄清）：{self.template.model_dump_json()}")
            if self.strict_completion:
                lines.append("本次交付物形态和章节已选定。服务启动后需要的内部工件可在计划中提出，直接按已选模板写。")
        if self.strict_completion:
            lines.append("计划关键主题请直接使用「目标」「范围」「验收」，把后续需要写入交付物的决定明确记录。")
        if self.corrections:
            lines.append("请修正上轮被拒或缺少的计划内容：\n" + "\n".join(self.corrections))
        if self.modify_note:
            lines.append(f"用户的计划修改意见：{self.modify_note}")
        if len(self.rounds) + 1 >= self.max_rounds:
            lines.append(
                "本轮是本次 Plan 的最后一轮模型请求。将本次已确认答案合并进计划正文，"
                "列明剩余开放问题和假设。仍缺关键决定时将 is_plan_completed 设为 false。"
            )
        return "\n".join(lines)

    def _readiness_gaps(self) -> list[str]:
        if not (self.strict_completion or self.had_rejected_ops):
            return []
        return readiness_issues(
            draft=self.draft, requirements=self.requirements, stages=self.stages,
            pending_gaps=self.pending_gaps, unanswered_critical=self.unanswered_critical,
        )

    def _active_readiness(self) -> list[str]:
        """B1（§6.2 opt-in）：strict 或已存在结构化条款时启用；否则恒空（默认路径零变化）。"""
        if not (self.strict_completion or self.requirements):
            return []
        return readiness_issues(
            draft=self.draft, requirements=self.requirements, stages=self.stages,
            pending_gaps=self.pending_gaps, unanswered_critical=self.unanswered_critical,
        )

    def _check_clarifications_in_draft(self) -> list[str]:
        checks = [
            f"围绕「{question}」，计划正文的适当条款落实用户明确选择「{answer}」，"
            "保留适用对象、明确限制和可核对的具体值。通读其余条款，确认没有相反做法"
            for question, answer in self.clarified.items()
        ]
        try:
            return review_conditions(
                self.requester, render_plan_document(self.draft, title=self.title), checks,
                context=f"原始需求：{self.user_text}。以用户明确的澄清答案为准，已确认的限制和数字需在正文中可找到。",
            )
        except (OutputError, RequestError) as exc:
            return [f"澄清内容暂未通过正文核对：{exc}"]

    def context(self, template: DocumentTemplate) -> PlanContext:
        document = render_plan_document(self.draft, title=self.title)
        context = PlanContext(
            template=template, user_text=self.user_text, document=document,
            clarified=self.clarified, assumptions=self.assumptions, open_items=self.open_items,
            ready=not (self.failure_reason or self.open_items or self.answers_pending)
            and self.confirmation not in ("stop", "modify"),
            answers_pending=self.answers_pending,
            strict_review=self.strict_completion, draft=self.draft, frame=self.frame,
            revision=self.revision,
            requirements=[r.model_copy(deep=True) for r in self.requirements],
            stages=[s.model_copy(deep=True) for s in self.stages],
            pending_gaps=[g.model_copy(deep=True) for g in self.pending_gaps],
            answer_sources=[a.model_copy(deep=True) for a in self.answer_sources],
            plan_state=self.plan_state,
        )
        if context.constraints():
            context.document += "\n## 澄清、假设与待确认\n\n" + context.constraints() + "\n"
        # B1（§6.2）：序列化前运行同一准备度检查——active 模式下未决缺口使计划不可拆解
        active_issues = self._active_readiness()
        if active_issues:
            context.open_items = list(dict.fromkeys([*context.open_items, *active_issues]))
            context.ready = False
            if context.plan_state != "plan_stopped":
                context.plan_state = "plan_pending"
        return context

    def _backfill_requirement(self, q: AskUserItem, answer: str, kind: str) -> None:
        """B1（§5.3）：答复按字段回填需求条款；用户来源提升 assumed/open → confirmed。

        缺省字段名与 PendingGap 创建口径一致（"answer"），保证需求级问题卡的
        缺口可被答复清除；幻影引用（未登记的需求）不回填，但答复仍清除对应缺口。
        """
        field = q.field or "answer"
        explicit_field = bool(q.field)
        requirement = next((r for r in self.requirements if r.id == q.requirement_id), None)
        if requirement is None:
            self.pending_gaps = [g for g in self.pending_gaps
                                 if not (g.requirement_id == q.requirement_id
                                         and g.field == field)]
            return
        if explicit_field and field == "text":
            requirement.text = answer
        elif explicit_field and field.startswith("measure."):
            attr = field.removeprefix("measure.")
            if requirement.measure is None:
                requirement.measure = RequirementMeasure()
            if attr == "value":
                parsed = _coerce_measure_value(answer)
                if parsed is not None:
                    requirement.measure.value = parsed
            else:
                setattr(requirement.measure, attr, answer)
        elif explicit_field:
            requirement.text = f"{requirement.text}（{field}：{answer}）"
        if kind == "user" and requirement.status in ("assumed", "open"):
            requirement.status = "confirmed"
        self.pending_gaps = [g for g in self.pending_gaps
                             if not (g.requirement_id == requirement.id
                                     and g.field == field)]

    @property
    def plan_state(self) -> str:
        """B1（§5 表格）：三态出口——派生口径与 pipeline 的 context.ready 完全一致。"""
        if self.confirmation == "stop":
            return "plan_stopped"
        ready = not (self.failure_reason or self.open_items or self.answers_pending) \
            and self.confirmation not in ("stop", "modify")
        return "plan_ready" if ready else "plan_pending"

    def _confirm(self, confirm_provider: ConfirmProvider | None) -> bool:
        """N17：is_plan_completed 只是提议，用户确认才进拆任务。"""
        if confirm_provider is None:
            self.confirmation = "confirm"   # 默认兼容 P0：不阻塞
            return True
        self.plan_document = render_plan_document(self.draft, title=self.title)
        try:
            signature = inspect.signature(confirm_provider)
            takes_draft = len(signature.parameters) >= 2
        except (TypeError, ValueError):
            takes_draft = False
        raw = (confirm_provider(self.plan_document, self.draft) if takes_draft
               else confirm_provider(self.plan_document))
        decision = normalize_confirm(raw)
        self.confirmation = decision.decision
        if decision.decision == "confirm":
            self._tell("✓ 计划书已由用户确认，可进入拆任务")
            return True
        if decision.decision == "stop":
            self._tell("■ 用户叫停：先按这个做，本轮不再拆任务")
            return False
        note = f"（用户修改意见：{decision.note[:120]}）" if decision.note else ""
        self.modify_note = decision.note or "按用户意见重新检查并调整计划"
        self._tell(f"↩ 用户要求修改计划书，回 Plan 补一轮 {note}")
        return False

    def step(self, answers_provider: AnswersProvider,
             confirm_provider: ConfirmProvider | None = None) -> PlanRoundOutput:
        """推进一轮：请求 → 程序应用 ops → 收答案 → 更新信息框架。"""
        if self.completed:
            raise RuntimeError("Plan 已完成，无需再推进")
        if len(self.rounds) >= self.max_rounds:
            self.completed = True
            self.budget_exhausted = True
            self._tell(f"▣ 已用完 {self.max_rounds} 轮 Plan 请求，保存待续写的草稿")
            return PlanRoundOutput(edit_plan_draft_ops=[], is_plan_completed=False, ask_user=[])
        round_no = len(self.rounds) + 1
        self._tell(f"▶ Plan 第 {round_no} 轮：完善计划草稿并判断信息是否足够")
        self.requester.progress = self._tell
        payload = self._payload()
        output: PlanRoundOutput | None = None
        last_error: OutputError | None = None
        for attempt in (1, 2):
            try:
                output = self.requester.request(
                    payload=payload,
                    instruct=PLAN_INSTRUCT,
                    system=PLAN_SYSTEM,
                    spec=PLAN_SPEC,
                    ensure=["edit_plan_draft_ops", "is_plan_completed", "ask_user"],
                    out_model=PlanRoundOutput,
                )
                break
            except OutputError as exc:
                last_error = exc
                if attempt == 2:
                    break
                # 带原因的修正重试（拆任务/Loop 同款）：不让确定性形状问题炸掉整条 pipeline
                self._tell(f"✗ 第 {round_no} 轮输出未过契约校验 → 带原因重试")
                payload = self._payload() + (
                    f"\n\n【上一次输出未通过契约校验，请修正后重新输出】\n{str(exc)[:300]}\n"
                    "注意：content 是 {主题: 细节} 键值对（1–4 个主题），每个 op 编辑一个计划条目。"
                )
            except RequestError as exc:
                if attempt == 1 and exc.retryable:
                    self._tell("↻ Plan 请求遇到暂时故障，重试一次")
                    continue
                self.failure_reason = "plan_request_failed"
                self.open_items = [f"Plan 请求失败：{exc}"]
                self.completed = True
                raise
        if output is None:
            # N9：连续输出不可用不再向上抛 RuntimeError——程序按假设收口，pipeline 继续。
            note = f"Plan 第 {round_no} 轮输出连续 2 次未过契约校验（{str(last_error)[:160]}）→ 按假设收口"
            self.warnings.append(note)
            self.assumptions.append(f"第 {round_no} 轮模型输出不可用：按最小范围假设推进")
            self._tell(f"⚠ {note}")
            self.completed = True
            # B1（§6.2 白名单修订）：收口路径同样运行准备度检查——有未决缺口时不再假装 ready
            active_issues = self._active_readiness()
            if active_issues:
                self.open_items = list(self.open_items) + active_issues
            fallback = PlanRoundOutput(edit_plan_draft_ops=[], is_plan_completed=True, ask_user=[])
            self.rounds.append(fallback)
            return fallback
        self.rounds.append(output)
        # B1（§5.5）：自适应预算每轮重估——只对已登记结构化条款的会话生效（opt-in）
        if self.adaptive_budget and self.requirements:
            needed = 2 + sum(1 for g in rank_gaps(self.frame)
                             if g.score >= 2 or g.must_ask) \
                + (1 if self.pending_gaps or self.answers_pending else 0) \
                + (1 if self.corrections else 0)
            self.max_rounds = min(SESSION_ROUND_CAP,
                                  max(self.max_rounds, len(self.rounds) + needed))

        ops = list(output.edit_plan_draft_ops)
        if len(ops) > 8:  # 单轮上限：超出部分不静默丢弃
            ops = ops[:8]
            note = f"本轮 {len(output.edit_plan_draft_ops)} 条 ops 超出单轮上限 8 条，仅应用前 8 条"
            self.warnings.append(note)
            self._tell(f"⚠ {note}")
        rejected = self.draft.apply_ops(ops)
        self.had_rejected_ops |= bool(rejected) or len(ops) != len(output.edit_plan_draft_ops)
        # A round with no applied edits cannot clear outstanding corrections.
        corrections = [] if len(ops) > len(rejected) else self.corrections
        self.corrections = list(dict.fromkeys([*corrections, *rejected]))
        if len(ops) != len(output.edit_plan_draft_ops):
            self.corrections.append("请补写上轮未应用的操作，单轮最多应用 8 条")
        applied = len(ops) - len(rejected)
        # B1（§5.2）：需求/阶段提议应用——程序校验引用，被拒项带具体原因进 corrections
        user_confirmed = any(s.kind == "user" for s in self.answer_sources)
        req_applied, req_rejected, touched_ids = apply_requirement_ops(
            self.requirements, list(output.requirement_ops),
            user_confirmed=user_confirmed)
        stage_applied, stage_rejected = apply_stage_ops(self.stages, list(output.stage_ops))
        if touched_ids:
            self.pending_gaps = [g for g in self.pending_gaps
                                 if g.requirement_id not in touched_ids]
        if req_rejected or stage_rejected:
            self.corrections = list(dict.fromkeys(
                [*self.corrections, *req_rejected, *stage_rejected]))
        if applied + len(req_applied) + len(stage_applied) > 0:
            self.revision += 1
        self._tell(f"✓ 第 {round_no} 轮：条目变更 {applied} 条"
                   f"{'（' + str(len(rejected)) + ' 条被拒绝）' if rejected else ''}，"
                   f"计划草稿现有 {len(self.draft.entries)} 条")

        # B1（§6.2）：active 模式下无论模型是否声明完成，都按实际草稿评估准备度
        if not output.is_plan_completed:
            active_gaps = self._active_readiness()
            if active_gaps:
                self.corrections = list(dict.fromkeys([*self.corrections, *active_gaps]))

        if output.is_plan_completed:
            gaps = self._active_readiness() or self._readiness_gaps()
            if self.answers_pending and not applied and not self.strict_completion:
                gaps.append("把已收到的澄清答案合并进计划正文")
            if not gaps and not self.corrections and self.strict_completion and self.clarified:
                gaps = self._check_clarifications_in_draft()
                self.answers_pending = bool(gaps)
            if self.corrections or gaps:
                self.corrections.extend(gaps)
                self._tell("↩ 计划仍需修正：" + "、".join(self.corrections))
                return output
            self.answers_pending = False
            if not self._confirm(confirm_provider):
                if self.confirmation == "stop":
                    self.completed = True     # 用户叫停：程序终局，不拆任务
                    self.plan_document = render_plan_document(self.draft, title=self.title)
                    return output
                # modify：回 Plan 补一轮；轮数用尽时下一轮 step 会按上限收口
                return output
            self.completed = True
            self.plan_document = render_plan_document(self.draft, title=self.title)
            self._tell("▣ 计划通过检查并经用户确认" if confirm_provider
                       else "▣ 计划通过检查，可进入拆解")
            return output

        if output.ask_user:
            self._tell(f"? 向你提出 {len(output.ask_user)} 个问题（一次只答一件事，回车跳过按假设）")
            answers = answers_provider(output.ask_user)
            provider_sources = getattr(answers_provider, "answer_sources", None) or {}
            blocking_reason = ""
            for q in output.ask_user:
                answer = answers.get(q.question)
                if answer:
                    self.answers_pending |= self.clarified.get(q.question) != answer
                    self.clarified[q.question] = answer
                    self.frame.record_answer(q.question, answer)
                    self.unanswered_critical.discard(q.question)
                    # B1（§6.2）：来源登记（--auto 填充=assumed_auto，其余非空答案=user）
                    kind = provider_sources.get(q.question, "user")
                    self.answer_sources.append(AnswerSource(
                        question=q.question, requirement_id=q.requirement_id,
                        field=q.field, answer=str(answer), kind=kind))
                    if q.requirement_id:
                        self._backfill_requirement(q, str(answer), kind)
                else:
                    normalized = re.sub(r"\s+", "", q.question)
                    self.ask_repeat_counts[normalized] = \
                        self.ask_repeat_counts.get(normalized, 0) + 1
                    if q.requirement_id:
                        gap = PendingGap(requirement_id=q.requirement_id,
                                         field=q.field or "answer",
                                         blocks=q.why or "")
                        if gap not in self.pending_gaps:
                            self.pending_gaps.append(gap)
                    # B1（§5.5）：同一问题连续 2 次无新答复且会话携带结构化条款/严格模式
                    # → 登记阻塞原因并收口（opt-in；旧式无条款会话保持假设收口行为不变）
                    blocking = (self.ask_repeat_counts[normalized] >= 2
                                and (self.strict_completion or bool(self.requirements)))
                    dimension = dimension_for_question(q.question)
                    if blocking:
                        blocking_reason = blocking_reason or \
                            f"重复追问无新证据，已阻塞：{q.question}"
                        self._tell(f"⛔ 同一问题连续无新答复，保存阻塞原因："
                                   f"{q.question[:40]}")
                    elif (self.template and self.template.reader_facing
                            and dimension in {"scope", "deliverable", "acceptance"}):
                        self.assumptions.append(f"{q.question} → 按原文给定的范围、章节和验收要求处理")
                    elif self.strict_completion and dimension in {"scope", "deliverable", "acceptance"}:
                        self.unanswered_critical.add(q.question)
                    else:
                        self.assumptions.append(q.question)
                        self.frame.record_assumption(q.question)
                    source_kind = provider_sources.get(q.question, "assumed_missing")
                    self.answer_sources.append(AnswerSource(
                        question=q.question, requirement_id=q.requirement_id,
                        field=q.field, answer="", kind=source_kind))
            if blocking_reason:
                # 不 break：同轮剩余问题卡的用户答案照常收集；阻塞原因进 corrections，
                # 由 run() 收口保留（open_items 重建基于 corrections，不再被冲掉）
                self.corrections = list(dict.fromkeys([*self.corrections, blocking_reason]))
                self.completed = True
        elif not rejected and not output.edit_plan_draft_ops:
            if not self.answers_pending:
                self.corrections.append("模型尚未确认计划完成")
                self.completed = True
        return output

    def run(self, answers_provider: AnswersProvider,
            confirm_provider: ConfirmProvider | None = None) -> PlanDraft:
        """跑到停止条件：完成 / 轮数上限 / 用户叫停。"""
        budget_source = "按信息缺口和章节依赖计算" if self.adaptive_budget else "按指定轮数"
        self._tell(f"Plan 请求上限 {self.max_rounds} 轮（{budget_source}）")
        while not self.completed:
            self.step(answers_provider, confirm_provider)
        self.open_items = (
            list(dict.fromkeys(self.corrections
                               + (self._active_readiness() or self._readiness_gaps())))
            if self.confirmation != "stop" else []
        )
        if self.confirmation == "modify":
            self.open_items.append(f"用户修改意见待处理：{self.modify_note}")
        elif confirm_provider is not None and self.confirmation == "pending" and not self.open_items:
            self.open_items.append("计划仍待确认")
        if self.answers_pending:
            self.open_items.append("最新澄清回答已保存，待合并进计划正文")
        if self.budget_exhausted and not self.open_items:
            self.open_items.append("本次 Plan 请求轮数已用完，计划仍待收口")
        return self.draft


def ask_item(question: str, *, why: str = "", default: str = "") -> AskUserItem:
    """构造一张问题卡（L3）：可选 why + 推荐默认答案。"""
    suggestions = [Suggestion(
        suggest_answer=default or "按最小范围假设推进",
        suggest_reason="默认建议，用户可回车采纳或修改",
        recommand=True,
    )]
    return AskUserItem(question=question, suggestion=suggestions, why=why)
