"""第 13 课契约层：Plan 模式、任务板、状态板 Loop 的全部数据结构。

对应 notebook 13：
- §2.4 / §2.8.2：AskUserQuestion、Suggestion、PlanEditOp、PlanRoundOutput
  （模型输出契约字段名按课程原样保留 `recommand`）；
- §2.6 / §2.9：PlanDraft（计划草稿，`plan_id: {主题: 细节}` 字典）与增量编辑；
- §3.2：Task / TaskBoard（模型拆任务，程序建状态——status/attempts 由程序持有）；
- §4.5–§4.7：ReviewVerdict（pass/retryable/blocked/fatal）、LoopConfig、LoopReport；
- P1（D4–D11）：InfoFrame/Gap、Guidance/ProgressLog、ReactState/ReActProposal、
  BoardDocument 与确认门契约。所有新契约 opt-in，旧的默认值保持不变。

信息框架（§2.1）三种状态：已知 / 未知 / 假设——未回答的提问按假设收口。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .templates import DocumentTemplate

# §2.1：信息框架三态
InfoStatus = Literal["known", "unknown", "assumption"]

# N14/P1：8 个维度固定，跨轮落盘时不允许模型悄悄增删维度。
INFO_DIMENSIONS: tuple[str, ...] = (
    "goal", "scope", "users", "constraints",
    "deliverable", "acceptance", "dependencies", "risks",
)
INFO_DIMENSION_LABELS: dict[str, str] = {
    "goal": "目标",
    "scope": "范围",
    "users": "用户",
    "constraints": "约束",
    "deliverable": "交付物",
    "acceptance": "验收",
    "dependencies": "依赖",
    "risks": "风险",
}

# N10/L10（P0/F8）：把两处数字收敛到同一个常量源（同一 policy 实例）。
# 数值保持 min_content=120 / deliverable_max=200：强改同值会破坏 v0.1 的 27 项基线。
@dataclass(frozen=True)
class ContentLengthPolicy:
    min_content: int = 120
    deliverable_max: int = 200


LENGTH_POLICY = ContentLengthPolicy()
MIN_CONTENT = LENGTH_POLICY.min_content
DELIVERABLE_MAX_CHARS = LENGTH_POLICY.deliverable_max


class Suggestion(BaseModel):
    """§2.8.2：一个建议答案（字段名按课程契约保留 `recommand`）。"""

    suggest_answer: str = Field(min_length=1)
    suggest_reason: str = Field(min_length=1)
    recommand: bool = False


class AskUserItem(BaseModel):
    """§2.8.2 的 ask_user 问题卡：一次只问一件事，≤3 个建议且至多一个推荐。

    P1/L3：新增可选 `why`——说明"为什么这是必须问的缺口"，供确认门展示。
    """

    question: str = Field(min_length=1)
    suggestion: list[Suggestion] = Field(min_length=1, max_length=3)
    why: str = ""                 # L3：可选原因，默认空串不影响旧契约
    # B1（§5.2 字段级澄清）：可选定位到需求条款与待补字段；空串=未定位（旧契约不变）
    requirement_id: str = ""
    field: str = ""

    @model_validator(mode="after")
    def _at_most_one_recommand(self) -> "AskUserItem":
        if sum(1 for s in self.suggestion if s.recommand) > 1:
            raise ValueError(f"每题最多一个 recommand=true: {self.question[:30]}")
        return self

    def recommended_answer(self) -> str | None:
        for s in self.suggestion:
            if s.recommand:
                return s.suggest_answer
        return None


class PlanEditOp(BaseModel):
    """§2.8.2：增量修改计划草稿——只写变化，不整篇重写。"""

    action: Literal["add", "remove", "edit"]
    target_id: str = ""
    content: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _content_shape(self) -> "PlanEditOp":
        if self.action != "add" and not self.target_id.strip():
            raise ValueError(f"action={self.action} 需要已有 target_id")
        if self.action in ("add", "edit") and not self.content:
            raise ValueError(f"action={self.action} 需要 content: {self.target_id}")
        if len(self.content) > 8:
            raise ValueError(f"单条 op 主题数过多（>8）: {self.target_id}")
        for topic, detail in self.content.items():
            if not str(topic).strip() or not str(detail).strip():
                raise ValueError(f"content 的主题与细节都不能为空: {self.target_id}")
        return self


class PlanDraft(BaseModel):
    """§2.6/§2.8.5：计划草稿——`plan_id: {主题: 细节}` 的字典。

    ops 由**程序**应用（§3.4：程序持状态）；edit/remove 引用不存在的
    plan_id 时拒绝该条并记录——不替模型编造目标条目。
    """

    entries: dict[str, dict[str, str]] = Field(default_factory=dict)
    rejected_ops: list[str] = Field(default_factory=list)

    def apply_ops(self, ops: list[PlanEditOp]) -> list[str]:
        """应用一轮增量编辑，返回被拒绝的 op 说明。"""
        rejected: list[str] = []
        for op in ops:
            if op.action == "add":
                target = op.target_id.strip()
                if target in self.entries:
                    rejected.append(f"add 目标已存在（应改用 edit）: {target}")
                    continue
                if not target:
                    suffix = len(self.entries) + 1
                    target = f"draft_{suffix}"
                    while target in self.entries:
                        suffix += 1
                        target = f"draft_{suffix}"
                self.entries[target] = dict(op.content)
            elif op.action == "edit":
                if op.target_id not in self.entries:
                    rejected.append(f"edit 目标不存在: {op.target_id}")
                    continue
                # edit 合并更新：只写要改的主题，未提及的主题保留（防多主题条目被整条覆盖丢数据）
                merged = dict(self.entries[op.target_id])
                merged.update(op.content)
                self.entries[op.target_id] = merged
            else:  # remove
                if op.target_id not in self.entries:
                    rejected.append(f"remove 目标不存在: {op.target_id}")
                    continue
                self.entries.pop(op.target_id)
        self.rejected_ops.extend(rejected)
        return rejected

    def to_text(self) -> str:
        lines = []
        for plan_id, content in self.entries.items():
            for topic, detail in content.items():
                lines.append(f"- [{plan_id}] {topic}：{detail}")
        return "\n".join(lines)


# ---------------- P1/D4：信息框架、缺口与确认门 ----------------

class InfoField(BaseModel):
    """N14：信息框架的一格（8 维 × 三态）。"""

    status: InfoStatus = "unknown"
    value: str = ""
    source: str = ""            # user / assumption / inferred / saved
    why: str = ""               # 该信息为何重要（可选）

    @model_validator(mode="after")
    def _value_matches_status(self) -> "InfoField":
        if self.status in ("known", "assumption") and not self.value.strip():
            raise ValueError(f"status={self.status} 必须有 value")
        return self

    def status_value(self) -> str:
        """返回该格当前可读值（供假设清单/摘要复用）。"""
        return self.value


class InfoFrame(BaseModel):
    """N12–N14：8 维信息框架，三态由程序持有，可跨轮落盘恢复。"""

    fields: dict[str, InfoField] = Field(
        default_factory=lambda: {d: InfoField() for d in INFO_DIMENSIONS}
    )

    @model_validator(mode="after")
    def _normalize_dimensions(self) -> "InfoFrame":
        extra = set(self.fields) - set(INFO_DIMENSIONS)
        if extra:
            raise ValueError(f"信息框架维度非法: {sorted(extra)}")
        for dim in INFO_DIMENSIONS:
            self.fields.setdefault(dim, InfoField())
        return self

    @classmethod
    def from_text(cls, user_text: str) -> "InfoFrame":
        """从用户原文建初始框架：只把原文视为目标已知，其余待补。"""
        text = user_text.strip()
        fields = {dim: InfoField() for dim in INFO_DIMENSIONS}
        fields["goal"] = InfoField(status="known", value=text[:300] or "完成用户任务",
                                   source="user")
        for dim, hints in _DIM_HINTS.items():
            if dim == "goal":
                continue
            hit = next((h for h in hints if h in text), "")
            if hit:
                fields[dim] = InfoField(status="known", value=f"原文提及：{hit}", source="user")
        # 依赖默认未知：若原文明确说"不依赖外部系统"，才算已知。
        if any(w in text for w in ("系统", "接口", "第三方", "平台")) and "不依赖" not in text:
            fields["dependencies"] = InfoField(status="unknown", why="原文提到外部依赖")
        return cls(fields=fields)

    def mark(self, dimension: str, status: InfoStatus, value: str,
             *, source: str = "user", why: str = "") -> None:
        """程序写一格：模型只能建议，状态由程序持有。"""
        if dimension not in INFO_DIMENSIONS:
            raise KeyError(f"未知信息维度: {dimension}")
        self.fields[dimension] = InfoField(
            status=status, value=value.strip(), source=source, why=why,
        )

    def record_answer(self, question: str, answer: str) -> None:
        """把用户回答落进对应维度；识别不出维度时记在 goal 上，不丢信息。"""
        dim = dimension_for_question(question)
        self.mark(dim, "known", f"{question} → {answer}", source="user")

    def record_assumption(self, question: str) -> None:
        """跳过的问题按假设收口（§2.4），不反复追问。"""
        dim = dimension_for_question(question)
        self.mark(dim, "assumption", f"按假设：{question}", source="assumption")

    def assumptions(self) -> list[str]:
        return [f.status_value() for f in self.fields.values()
                if f.status == "assumption"]

    def clarified(self) -> dict[str, str]:
        return {dim: f.value for dim, f in self.fields.items() if f.status == "known"}

    def summary(self) -> str:
        """给模型看的紧凑摘要（P1/D5：payload 注入，防重复追问）。"""
        lines: list[str] = []
        for dim in INFO_DIMENSIONS:
            f = self.fields[dim]
            label = INFO_DIMENSION_LABELS[dim]
            value = f.value or "（待补）"
            lines.append(f"- {label}({dim}) [{f.status}] {value}")
        return "\n".join(lines)


_DIM_HINTS: dict[str, tuple[str, ...]] = {
    "goal": ("目标", "目的", "为什么", "要解决"),
    "scope": ("范围", "边界", "包含", "不写", "场景"),
    "users": ("用户", "角色", "受众", "谁用", "人群"),
    "constraints": ("约束", "限制", "时间", "预算", "技术栈", "口径"),
    "deliverable": ("交付", "产物", "输出", "格式", "篇幅", "字数"),
    "acceptance": ("验收", "完成标准", "判定", "怎么算", "标准"),
    "dependencies": ("依赖", "系统", "接口", "第三方", "外部", "平台"),
    "risks": ("风险", "开放问题", "待确认", "不确定"),
}


def dimension_for_question(question: str) -> str:
    """把问题文本归一到 8 维之一（规则匹配，不调模型）。"""
    for dim, hints in _DIM_HINTS.items():
        if any(h in question for h in hints):
            return dim
    return "goal"


class Gap(BaseModel):
    """N13/L1：缺口 = 影响 × 不确定性，程序排序并截取前 3。"""

    dimension: str
    question: str = Field(min_length=1)
    impact: float = Field(ge=0.0, le=3.0)          # 0–3
    uncertainty: float = Field(ge=0.0, le=1.0)     # 0–1
    score: float = 0.0                             # 由程序计算，不接受模型自报
    why: str = ""                                  # L3：问题卡原因
    must_ask: bool = False                         # L1：优先级冲突类必须问用户

    @model_validator(mode="after")
    def _calc_score(self) -> "Gap":
        if self.dimension not in INFO_DIMENSIONS:
            raise ValueError(f"缺口维度非法: {self.dimension}")
        self.score = round(self.impact * self.uncertainty, 4)
        return self


REACT_ACTIONS: tuple[str, ...] = (
    "read_upstream", "write_draft", "check_done_when", "submit", "ask_user",
)


class ReactState(BaseModel):
    """N1：内层 ReAct 的逐步状态（草稿与正式槽位分离）。"""

    task_id: str
    step: int = 0
    max_steps: int = 6
    draft: str = ""
    observations: list[str] = Field(default_factory=list)
    seen_signatures: list[str] = Field(default_factory=list)
    last_error: str = ""
    status: Literal["running", "submitted", "blocked", "failed"] = "running"
    question: str = ""
    reason: str = ""


class ReActProposal(BaseModel):
    """N1：内层模型的下一步提议——action 只能是 5 个白名单动作。"""

    thought: str = Field(min_length=1)
    action: Literal["read_upstream", "write_draft", "check_done_when", "submit", "ask_user"]
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _args_shape(self) -> "ReActProposal":
        if self.action == "write_draft" and not str(self.args.get("content", "")).strip():
            raise ValueError("write_draft 需要 args.content")
        if self.action == "read_upstream" and not str(self.args.get("slot", "")).strip():
            raise ValueError("read_upstream 需要 args.slot")
        if self.action == "ask_user" and not str(self.args.get("question", "")).strip():
            raise ValueError("ask_user 需要 args.question")
        return self


class Guidance(BaseModel):
    """N2：每轮注入模型的软指引，9 个字段缺一不可。"""

    overall_goal: str
    current_milestone: str
    why_now: str
    done_when: str
    upstream_summary: str
    remaining_work: str
    suggested_strategy: str
    avoid: str
    # 语义统一（P2-7）：budget_left 统一表示"剩余预算（次数：外层=剩余轮数，
    # 内层=剩余步数）"；秒级时间预算由 ReAct 内部 elapsed 判定，不混入本字段。
    budget_left: float = Field(
        default=120.0,
        description="剩余预算（次数口径：外层 Loop=剩余轮数；内层 ReAct=剩余步数）",
    )


class ProgressLog(BaseModel):
    """N2：一步一记录——有没有真的前进由程序判定，不由模型自报。"""

    step: int
    task_id: str
    action: str
    evidence: str = ""
    made_progress: bool = False
    signature: str = ""


class BoardDocument(BaseModel):
    """N3：带缺口的交付文档契约（质量三级）。"""

    document: str
    quality: Literal["full", "partial", "blocked"]
    gaps: list[str] = Field(default_factory=list)
    slots: list[str] = Field(default_factory=list)


ConfirmDecision = Literal["confirm", "modify", "stop"]


class PlanConfirmResult(BaseModel):
    """N17：计划书确认门三态——程序持有终局权。"""

    decision: ConfirmDecision
    note: str = ""


ConfirmProvider = Any  # Callable[[str, PlanDraft], PlanConfirmResult | str]（避免循环 type 依赖）


def normalize_confirm(value: Any) -> PlanConfirmResult:
    """把 provider 的返回值（字符串或模型）归一成三态契约。"""
    if isinstance(value, PlanConfirmResult):
        return value
    text = str(value or "").strip()
    if not text:
        return PlanConfirmResult(decision="confirm", note="")
    lowered = text.lower()
    if "先按这个做" in text or "先这样" in text or "叫停" in text or "stop" in lowered:
        return PlanConfirmResult(decision="stop", note=text)
    if "修改" in text or "补充" in text or "不行" in text or "modify" in lowered:
        return PlanConfirmResult(decision="modify", note=text)
    return PlanConfirmResult(decision="confirm", note=text)


# §3.2：任务状态由程序持有，模型不直接改
TaskStatus = Literal["pending", "running", "done", "blocked"]


# ---------------- B1（第一批）：需求条款、阶段、缺口与结构化证据 ----------------

RequirementKind = Literal["goal", "scope", "deliverable", "constraint", "acceptance"]
RequirementStatus = Literal["confirmed", "assumed", "open"]
RequirementSeverity = Literal["required", "optional"]


class RequirementMeasure(BaseModel):
    """量化条款的结构化口径（设计稿 §4）：比例→分母，预算→金额单位。"""

    operator: str = ""           # ">=" / "<=" / "==" / ">" / "<"
    value: float | None = None
    unit: str = ""               # "%"、"分钟"、"元"…
    numerator: str = ""
    denominator: str = ""        # 统计分母
    observation_point: str = ""  # 计时点/观测窗口
    evidence_source: str = ""    # 观测来源


class Requirement(BaseModel):
    """原始需求与澄清中的结构化条款（§4）。id 由程序分配（R1..Rn）。"""

    id: str
    text: str = Field(min_length=1)
    kind: RequirementKind = "constraint"
    status: RequirementStatus = "assumed"
    severity: RequirementSeverity = "required"
    source_refs: list[str] = Field(default_factory=list)
    measure: RequirementMeasure | None = None


class PlanStage(BaseModel):
    """计划阶段（§4）：引用必须可解析、依赖成 DAG（校验在 task_board/plan_mode）。"""

    id: str
    purpose: str = Field(min_length=1)
    requirement_ids: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    expected_artifacts: list[str] = Field(default_factory=list)  # 第一版引用章节槽位
    exit_criteria: list[str] = Field(default_factory=list)


class PendingGap(BaseModel):
    """待补缺口（§4）：{requirement_id, field, blocks}。"""

    requirement_id: str = Field(min_length=1)
    field: str = Field(min_length=1)
    blocks: str = ""


class AcceptanceItem(BaseModel):
    """任务验收项（§4）：文本+需求 ID+最低/目标线+检查方式。id 程序分配。"""

    id: str = ""
    text: str = Field(min_length=1)
    requirement_id: str = ""
    level: Literal["minimum", "target"] = "minimum"
    check_mode: Literal["prose", "absence", "numeric", "manual"] = "prose"


class CriterionReview(BaseModel):
    """逐准则结构化裁决（§4/§6.4）：从 review 私有 _Finding 升格。"""

    criterion_id: str
    met: bool
    evidence: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    absence_checked: bool = False
    note: str = ""
    content_fingerprint: str = ""   # 绑定被审内容版本
    failure_kind: Literal[
        "met", "unmet", "missing_or_duplicate", "invalid_evidence", "absence_ok",
        "unlocatable_quote",
    ] = "unmet"


VerdictKind = Literal["pass", "retryable", "blocked", "fatal"]


class TaskReviewResult(BaseModel):
    """一次任务验收的结构化结果（§4：为每项准则保存裁决和证据）。"""

    task_id: str
    verdict: VerdictKind = "retryable"
    findings: list[CriterionReview] = Field(default_factory=list)
    content_fingerprint: str = ""
    note: str = ""


class AnswerSource(BaseModel):
    """答复/假设的决策来源（§6.2）：提升 confirmed 的唯一依据。"""

    question: str
    requirement_id: str = ""
    field: str = ""
    answer: str = ""
    kind: Literal["user", "material", "assumed_auto", "assumed_missing"] = "user"


class RequirementOp(BaseModel):
    """Plan 每轮的需求条款变更提议（§5 开篇）。id 由程序分配，模型不填。"""

    action: Literal["add", "update", "confirm", "assume"]
    id: str = ""                  # update/confirm/assume 必填
    text: str = ""                # add 必填
    kind: RequirementKind | None = None
    severity: RequirementSeverity | None = None
    status: RequirementStatus | None = None
    measure: RequirementMeasure | None = None
    source_refs: list[str] = Field(default_factory=list)
    field: str = ""               # update 定位子字段（如 measure.denominator）
    field_value: str = ""

    @model_validator(mode="after")
    def _shape(self) -> "RequirementOp":
        if self.action != "add" and not self.id.strip():
            raise ValueError(f"action={self.action} 需要已有需求 id")
        if self.action == "add" and not self.text.strip():
            raise ValueError("add 需求提议必须给 text")
        return self


class StageOp(BaseModel):
    """Plan 每轮的阶段提议（§5 开篇）。id 由程序分配。"""

    action: Literal["add", "update"] = "add"
    id: str = ""
    purpose: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    expected_artifacts: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _shape(self) -> "StageOp":
        if self.action != "add" and not self.id.strip():
            raise ValueError(f"action={self.action} 需要已有阶段 id")
        if self.action == "add" and not self.purpose.strip():
            raise ValueError("add 阶段提议必须给 purpose")
        return self


# §2.8.2：Plan 模式单轮的模型输出契约（B1 起定义移至 RequirementOp/StageOp 之后，
# 因新增可选字段引用它们；字段与校验行为和原位置完全一致）
class PlanRoundOutput(BaseModel):
    """§2.8.2：Plan 模式单轮的模型输出契约。"""

    edit_plan_draft_ops: list[PlanEditOp] = Field(max_length=10)
    is_plan_completed: bool
    ask_user: list[AskUserItem] = Field(max_length=3, default_factory=[])
    # B1（§5 开篇）：需求/阶段变更提议——可选键，旧输出不含时默认为空
    requirement_ops: list[RequirementOp] = Field(default_factory=list)
    stage_ops: list[StageOp] = Field(default_factory=list)

    @model_validator(mode="after")
    def _completed_means_no_questions(self) -> "PlanRoundOutput":
        if self.is_plan_completed and self.ask_user:
            raise ValueError("is_plan_completed=true 时 ask_user 必须为空")
        return self


class Task(BaseModel):
    """§3.2：任务契约——四个关键字段 deliverable / done_when / result_slot / status。

    P1/D4 新增字段全部有默认值：旧调用方（含 v0.1/v0.2 测试）无需改动；
    ``execution_mode`` 默认 ``direct``，只有显式 ``react`` 才进内层回路。
    """

    id: str
    title: str
    deliverable: str = Field(min_length=1)      # 简短交付物描述，不写正文
    done_when: list[str] = Field(min_length=1)  # 仅凭当前任务正文可检查
    result_slot: str = Field(min_length=1)      # 一个任务一个内容槽位
    depends_on: list[str] = Field(default_factory=list)
    status: TaskStatus = "pending"
    attempts: int = 0
    last_feedback: str = ""      # N20：retryable 回 pending 时随任务带回的验收反馈
    # ---- P1 新增（opt-in 默认值）----
    execution_mode: Literal["direct", "react"] = "direct"
    max_steps: int = Field(default=6, ge=1, le=20)
    budget_s: float = Field(default=120.0, gt=0.0)
    required: bool = True
    minimum_done_when: list[str] = Field(default_factory=list)
    target_done_when: list[str] = Field(default_factory=list)
    # P2-4：内层 ReAct 未完成（blocked/failed）时持久化的草稿；任务复活后从它继续。
    react_draft: str = ""
    min_chars: int | None = None
    max_chars: int | None = None
    review_with_evidence: bool = False
    review_note: str = ""
    decision_ids: list[str] = Field(default_factory=list)
    # ---- B1（第一批）：条款与阶段引用、结构化验收项（全默认值 opt-in）----
    stage_id: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    acceptance_items: list[AcceptanceItem] = Field(default_factory=list)
    input_refs: list[str] = Field(default_factory=list)


class PlanContext(BaseModel):
    """Planning state passed intact to split, execution and stage resume."""

    template: DocumentTemplate
    user_text: str = ""
    document: str = ""
    clarified: dict[str, str] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    open_items: list[str] = Field(default_factory=list)
    ready: bool = True
    answers_pending: bool = False
    strict_review: bool = False
    draft: PlanDraft = Field(default_factory=PlanDraft)
    frame: InfoFrame | None = None
    # ---- B1（第一批）：结构化计划状态（全默认值，旧 JSON 缺字段照读）----
    schema_version: int = 1
    revision: int = 1
    requirements: list[Requirement] = Field(default_factory=list)
    stages: list[PlanStage] = Field(default_factory=list)
    pending_gaps: list[PendingGap] = Field(default_factory=list)
    answer_sources: list[AnswerSource] = Field(default_factory=list)
    document_edited: bool = False      # 手改正文标记（§6.5）
    plan_state: str = ""               # plan_ready / plan_pending / plan_stopped

    def constraints(self) -> str:
        lines = [f"- （已澄清）{question} → {answer}" for question, answer in self.clarified.items()]
        lines.extend(f"- 按假设推进：{item}" for item in self.assumptions)
        lines.extend(f"- 待确认：{item}" for item in self.open_items)
        return "\n".join(lines)

    @property
    def decisions(self) -> dict[str, str]:
        return {f"D{index}": f"{question} → {answer}"
                for index, (question, answer) in enumerate(self.clarified.items(), 1)}


class TaskBoard(BaseModel):
    """§3.2：任务板 = 任务列表 + 结果槽位。状态与槽位都由程序持有。

    ``goal`` 是冗余的自描述元信息（拆任务时从计划书抄录），让任务板
    单文件可读、可审计；权威目标仍在上层 Plan 文书（§2.9.4 分层）。
    """

    goal: str = ""
    tasks: list[Task] = Field(min_length=1)
    slots: dict[str, Any] = Field(default_factory=dict)
    template: DocumentTemplate | None = None
    plan: PlanContext | None = None
    strict_review: bool = False
    summaries: dict[str, str] = Field(default_factory=dict)
    execution_context: str = ""
    not_applicable: dict[str, str] = Field(default_factory=dict)
    delivery_review_signature: str = ""
    # ---- B1（第一批）：计划版本、逐任务结构化评审、输入指纹（第二批写入）----
    schema_version: int = 1
    plan_revision: int = 0
    requirement_reviews: list[TaskReviewResult] = Field(default_factory=list)
    consumed_fingerprints: dict[str, str] = Field(default_factory=dict)

    def task(self, task_id: str) -> Task:
        for t in self.tasks:
            if t.id == task_id:
                return t
        raise KeyError(f"任务不存在: {task_id}")

    @property
    def filled(self) -> int:
        return sum(1 for v in self.slots.values() if v)

    def progress(self) -> str:
        return f"已填槽位 {self.filled}/{len(self.slots)}"


class ReviewVerdict(BaseModel):
    """§4.5：验收裁决——确定性检查（程序）+ 语义自检（模型）合成的结论。"""

    kind: VerdictKind
    feedback: str = ""          # retryable 时回填给下一轮的缺口说明
    question: str = ""          # blocked 时向用户提出的问题
    default: str = ""           # blocked 时模型推荐的默认处理方式（用户可回车采纳）
    # ---- B1（第一批）：逐准则证据与被审内容指纹 ----
    findings: list[CriterionReview] = Field(default_factory=list)
    content_fingerprint: str = ""


class LoopConfig(BaseModel):
    """§4.7：收敛配置——预算与停滞检测（P1/D4 增 max_replan）。"""

    max_attempts_per_task: int = 2
    max_rounds: int = 24
    stall_limit: int = 3        # 连续 N 轮没有新槽位被填且没有新问题 → 停滞
    max_replan: int = 1         # N6：全局重规划上限


class RoundLog(BaseModel):
    """§4.9：一轮的选择、裁决与状态变化（进度按槽位，不按轮数）。"""

    round: int
    task_id: str | None = None          # None = 未选任务（收敛/预算停止）
    action: str                          # generate / retry_pending / blocked_ask / converge / stall_stop / budget_stop
    verdict: str = ""
    progress: str = ""
    note: str = ""
    state_transition: str = ""           # N20：如 "running→pending(attempts=1)"，轮迹可追溯


class LoopReport(BaseModel):
    """§4.7–§4.9：Loop 的完整轨迹与终态。"""

    board: TaskBoard
    logs: list[RoundLog] = Field(default_factory=list)
    finished_reason: str = ""            # slots_filled / all_terminal / budget / stall
    open_questions: list[str] = Field(default_factory=list)  # blocked 任务向用户的问题（可回答）
    violations: list[str] = Field(default_factory=list)      # fatal 边界违规（需回退任务板修正，不问用户）
    question_defaults: dict[str, str] = Field(default_factory=dict)  # 任务号 → 推荐默认答案
    summaries: dict[str, str] = Field(default_factory=dict)  # 已完成槽位的一句话概要（供组装摘要表）
    replan_count: int = 0                # N6：已发生的重规划次数
    replan_reason: str = ""              # N6：重规划路径与原因

    @property
    def blocked_tasks(self) -> list[Task]:
        return [t for t in self.board.tasks if t.status == "blocked"]


def stable_signature(*parts: Any) -> str:
    """通用稳定签名（P1/D6/D7 复用）：同参数必得同摘要。"""
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------- N18 误伤修复：denylist 命中的否定语境判定 ----------------

_NEGATION_WORDS: tuple[str, ...] = ("无", "未", "没有", "不", "非", "勿", "别")
_NEGATION_SEPARATORS: tuple[str, ...] = ("，", "。", "；", "：", ",", ";", ":", "\n")


def hit_in_negation_context(text: str, hit_start: int) -> bool:
    """判断 ``text[hit_start:]`` 处的 denylist 命中是否处于否定语境。

    规则：取命中词所在分句（以逗号/句号/分号/冒号/换行为界，顿号不分句——
    「不含 A、B」是一个否定覆盖多项），该分句内出现任一否定词即视为
    否定式声明（如「正文不含上线后收益数字」），放行；
    「上线后次日留存达到 40%」这类肯定式引用未来结果仍会被拒绝。
    """
    seg_start = -1
    for sep in _NEGATION_SEPARATORS:
        seg_start = max(seg_start, text.rfind(sep, 0, hit_start))
    segment = text[seg_start + 1: hit_start + 16]
    return any(neg in segment for neg in _NEGATION_WORDS)
