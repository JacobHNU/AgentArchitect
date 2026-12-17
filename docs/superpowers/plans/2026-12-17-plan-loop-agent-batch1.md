# plan_loop_agent 第一批（打通条款和证据）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 打通「需求条款 Requirement → 计划阶段 PlanStage → 任务引用 → 逐准则复核证据」结构化链路（设计稿第一批，依据 docs/superpowers/specs/2026-12-17-plan-loop-agent-three-batches-design.md §6）。

**Architecture:** 契约层一次定型（全默认值），plan_mode 增独立准备度与字段级澄清，task_board 校验条款→任务引用并逐条款复核，review.py 结构化入口 + 旧壳，loop 裁决附逐项证据，pipeline/demo 原子写与版本字段。所有新行为 opt-in：`plan.requirements` 为空时默认路径与现状逐字节等价。

**Tech Stack:** Python 3 + Pydantic v2 + JsonRequester（可注入假 requester 离线测试）。

## Global Constraints（每一任务隐含遵守）

- 新契约字段一律 `default`/`default_factory`；263 个存量测试默认路径断言零改动全过（白名单：§5.7 两项，见 Task 9）。
- 不碰：`Guidance` 9 字段、`LENGTH_POLICY` 数值、`decisions` D1..Dn 编号、split payload 既有分节前缀（`【计划书】` 等）、`InfoFrame` 往返形状。
- 重试 payload 中缺口以 ID 引用（R4/T3/字段名），不回显违规原文。
- 新共享类型一律放 contracts.py；`storage.py` 是唯一新文件。
- 测试命令：仓库根目录 `python -m pytest src/code/plan_loop_agent/tests -q`（全量门禁）；金丝雀 `python -m pytest src/code/product_agent/tests -q` 不动。
- Windows 控制台 GBK：pytest 输出中文正常（pytest 内部处理），脚本打印中文需 `PYTHONUTF8=1`。
- 每任务一个 commit；全量测试过了才 commit。

---

### Task 1: 契约层新类型与扩展

**Files:**
- Modify: `src/code/plan_loop_agent/contracts.py`（Task 类后、PlanContext 区域）
- Modify: `src/code/plan_loop_agent/__init__.py`
- Test: `src/code/plan_loop_agent/tests/test_p1_contracts_plan.py`（追加）

**Interfaces (Produces):**
- `RequirementMeasure`、`Requirement(id/text/kind/status/severity/source_refs/measure)`、`PlanStage(id/purpose/requirement_ids/depends_on/expected_artifacts/exit_criteria)`、`PendingGap(requirement_id/field/blocks)`、`AcceptanceItem(id/text/requirement_id/level/check_mode)`、`CriterionReview(criterion_id/met/evidence/evidence_ids/absence_checked/note/content_fingerprint/failure_kind)`、`TaskReviewResult(task_id/verdict/findings/content_fingerprint/note)`、`AnswerSource(question/requirement_id/field/answer/kind)`
- `RequirementOp`、`StageOp`（Task 4 用）
- `PlanContext` 新字段：`schema_version=1, revision=1, requirements=[], stages=[], pending_gaps=[], answer_sources=[], document_edited=False, plan_state=""`
- `Task` 新字段：`stage_id="", requirement_ids=[], acceptance_items=[], input_refs=[]`
- `TaskBoard` 新字段：`schema_version=1, plan_revision=0, requirement_reviews=[], consumed_fingerprints={}`
- `ReviewVerdict` 新字段：`findings=[], content_fingerprint=""`

- [ ] **Step 1: 写失败测试**（追加到 test_p1_contracts_plan.py 末尾）

```python
# ---------- B1/契约：需求条款、阶段、缺口与结构化裁决 ----------

def test_b1_requirement_and_stage_defaults_and_roundtrip():
    from src.code.plan_loop_agent.contracts import (
        PendingGap, PlanStage, Requirement, RequirementMeasure,
    )
    r = Requirement(id="R4", text="至少 80% 的首次夜间到访者无需人工协助完成自助借书",
                    kind="acceptance", status="confirmed", severity="required",
                    source_refs=["clarification:Q2"],
                    measure=RequirementMeasure(operator=">=", value=80, unit="%"))
    assert r.measure.value == 80 and r.measure.numerator == ""
    s = PlanStage(id="S1", purpose="定义范围与交接", requirement_ids=["R4"])
    g = PendingGap(requirement_id="R5", field="minimum_sample_size", blocks="pilot_conclusion")
    ctx = PlanContext(template=None) if False else None  # PlanContext 需模板，往返测试在下方 board 用例覆盖
    # JSON 往返
    r2 = Requirement.model_validate_json(r.model_dump_json())
    assert r2 == r and r2.measure.unit == "%"
    assert PlanStage.model_validate_json(s.model_dump_json()) == s
    assert PendingGap.model_validate_json(g.model_dump_json()) == g


def test_b1_plan_context_new_fields_default_and_roundtrip():
    from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE
    ctx = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u")
    assert ctx.schema_version == 1 and ctx.revision == 1
    assert ctx.requirements == [] and ctx.stages == []
    assert ctx.pending_gaps == [] and ctx.answer_sources == []
    assert ctx.document_edited is False and ctx.plan_state == ""
    restored = PlanContext.model_validate_json(ctx.model_dump_json())
    assert restored.revision == 1 and restored.plan_state == ""
    assert restored.template == PRODUCT_DESIGN_TEMPLATE


def test_b1_task_board_new_fields_default():
    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
    assert task.stage_id == "" and task.requirement_ids == []
    assert task.acceptance_items == [] and task.input_refs == []
    board = TaskBoard(tasks=[task])
    assert board.schema_version == 1 and board.plan_revision == 0
    assert board.requirement_reviews == [] and board.consumed_fingerprints == {}
    # 旧 JSON（无新字段）照读
    legacy = TaskBoard.model_validate_json(
        TaskBoard(tasks=[task]).model_dump_json())
    assert legacy.schema_version == 1


def test_b1_review_verdict_findings_default():
    v = ReviewVerdict(kind="pass")
    assert v.findings == [] and v.content_fingerprint == ""
```

（`ReviewVerdict` 已在文件顶部 import，若无则补。）

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest src/code/plan_loop_agent/tests/test_p1_contracts_plan.py -q`
Expected: FAIL（ImportError/AttributeError：Requirement 等不存在）

- [ ] **Step 3: 实现 contracts.py**（在 `TaskStatus = ...` 行后插入以下区块；并按 Interfaces 修改 Task/PlanContext/TaskBoard/ReviewVerdict 字段）

```python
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
    ] = "unmet"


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
```

字段插入（保持既有字段不动，只追加带默认值的新字段）：
- `Task`（`decision_ids` 行后）：`stage_id: str = ""`、`requirement_ids: list[str] = Field(default_factory=list)`、`acceptance_items: list[AcceptanceItem] = Field(default_factory=list)`、`input_refs: list[str] = Field(default_factory=list)`
- `PlanContext`（`frame` 行后）：`schema_version: int = 1`、`revision: int = 1`、`requirements: list[Requirement] = Field(default_factory=list)`、`stages: list[PlanStage] = Field(default_factory=list)`、`pending_gaps: list[PendingGap] = Field(default_factory=list)`、`answer_sources: list[AnswerSource] = Field(default_factory=list)`、`document_edited: bool = False`、`plan_state: str = ""`
- `TaskBoard`（`delivery_review_signature` 行后）：`schema_version: int = 1`、`plan_revision: int = 0`、`requirement_reviews: list[TaskReviewResult] = Field(default_factory=list)`、`consumed_fingerprints: dict[str, str] = Field(default_factory=dict)`
- `ReviewVerdict`（`default` 行后）：`findings: list[CriterionReview] = Field(default_factory=list)`、`content_fingerprint: str = ""`

- [ ] **Step 4: `__init__.py` 导出**：imports 区加 `AcceptanceItem, AnswerSource, CriterionReview, PendingGap, PlanStage, Requirement, RequirementMeasure, RequirementOp, StageOp, TaskReviewResult`；`__all__` 同步加这 10 个名字。

- [ ] **Step 5: 跑全量测试**

Run: `python -m pytest src/code/plan_loop_agent/tests src/code/product_agent/tests -q`
Expected: 全过（新增 4 个 + 存量 263 个）

- [ ] **Step 6: Commit**

```bash
git add src/code/plan_loop_agent/contracts.py src/code/plan_loop_agent/__init__.py src/code/plan_loop_agent/tests/test_p1_contracts_plan.py
git commit -m "B1 契约层：Requirement/PlanStage/PendingGap/结构化裁决与来源契约（全默认值）"
```

---

### Task 2: 原子写 helper（storage.py）

**Files:**
- Create: `src/code/plan_loop_agent/storage.py`
- Test: `src/code/plan_loop_agent/tests/test_storage_atomic.py`（新建）
- Modify（调用点替换，随 Task 10 统一接线；本任务只交付 helper）：`demo.py`、`pipeline.py`、`plan_mode.py` 暂不动

**Interfaces (Produces):**
- `atomic_write_text(path: Path, text: str) -> Path`、`atomic_write_json(path: Path, payload: str) -> Path`（payload 为已序列化 JSON 字符串；均同目录临时文件 + `os.replace`，try/finally 清理，返回最终路径）

- [ ] **Step 1: 失败测试**（新建 test_storage_atomic.py）

```python
"""B1：原子写 helper——同目录临时文件替换，异常不留残留。零凭据离线。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.code.plan_loop_agent.storage import atomic_write_json, atomic_write_text


def test_atomic_write_text_replaces_and_cleans_temp(tmp_path: Path):
    target = tmp_path / "out.json"
    atomic_write_text(target, "第一版")
    atomic_write_text(target, "第二版")
    assert target.read_text(encoding="utf-8") == "第二版"
    leftovers = [p for p in tmp_path.iterdir() if p.name != "out.json"]
    assert leftovers == []


def test_atomic_write_json_writes_payload(tmp_path: Path):
    target = tmp_path / "nested" / "board.json"
    atomic_write_json(target, '{"schema_version": 1}')
    assert target.read_text(encoding="utf-8") == '{"schema_version": 1}'
    assert (tmp_path / "nested").is_dir()


def test_atomic_write_failure_leaves_original(tmp_path: Path, monkeypatch):
    import src.code.plan_loop_agent.storage as storage
    target = tmp_path / "keep.txt"
    atomic_write_text(target, "原文")

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(storage.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_text(target, "新文")
    assert target.read_text(encoding="utf-8") == "原文"
    assert [p for p in tmp_path.iterdir() if p.name != "keep.txt"] == []
```

- [ ] **Step 2: 跑测试确认失败**：`python -m pytest src/code/plan_loop_agent/tests/test_storage_atomic.py -q` → ImportError

- [ ] **Step 3: 实现 storage.py**

```python
"""B1：统一原子落盘（设计稿 §7.3）——同目录临时文件 + os.replace。

落盘失败时保留最后一份有效快照，不产生半截文件；调用方捕获异常后
按「最后有效快照恢复」语义处理，本模块只保证不破坏旧文件。
"""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def atomic_write_json(path: Path, payload: str) -> Path:
    return atomic_write_text(path, payload)
```

- [ ] **Step 4: 跑测试通过**；全量 `python -m pytest src/code/plan_loop_agent/tests -q` 全过
- [ ] **Step 5: Commit**

```bash
git add src/code/plan_loop_agent/storage.py src/code/plan_loop_agent/tests/test_storage_atomic.py
git commit -m "B1 原子写 helper：storage.py 临时文件+os.replace，失败保留旧快照"
```

---

### Task 3: review.py 结构化入口 review_requirements()

**Files:**
- Modify: `src/code/plan_loop_agent/review.py`
- Test: `src/code/plan_loop_agent/tests/test_review_structured.py`（新建）

**Interfaces:**
- Consumes: contracts.`CriterionReview`、contracts.`stable_signature`
- Produces: `ReviewOutcome(findings: list[CriterionReview], content_fingerprint: str, unexpected_ids: list[str])`；`review_requirements(requester, content, conditions, *, context="") -> ReviewOutcome`（请求异常照旧向上抛）；`review_conditions(...)` 签名与返回**逐字不变**（内部改调 review_requirements）

- [ ] **Step 1: 失败测试**（新建 test_review_structured.py）

```python
"""B1：review 结构化入口——逐准则裁决+内容指纹；旧壳字符串逐字不变。"""
from __future__ import annotations

from src.code.plan_loop_agent.review import review_conditions, review_requirements


class ReviewFake:
    """按注入的 findings 原样返回（跳过真实模型）。"""

    def __init__(self, findings: list[dict]) -> None:
        self.findings = findings
        self.progress = None

    def request(self, **kwargs):
        return {"findings": self.findings}


CONTENT = "正文包含上线后回滚预案一节。\n试点期间首次夜间到访者达到 80%。"


def test_b1_review_requirements_structured_findings_and_fingerprint():
    outcome = review_requirements(
        ReviewFake([
            {"criterion_id": "C1", "met": True, "evidence_ids": ["P1"], "note": ""},
            {"criterion_id": "C2", "met": False, "note": "缺样本量口径"},
        ]),
        CONTENT,
        ["正文包含上线后回滚预案一节", "写明达标结论的最低样本量"],
    )
    assert [f.criterion_id for f in outcome.findings] == ["C1", "C2"]
    assert outcome.findings[0].failure_kind == "met"
    assert outcome.findings[1].failure_kind == "unmet"
    assert outcome.content_fingerprint
    assert all(f.content_fingerprint == outcome.content_fingerprint for f in outcome.findings)


def test_b1_review_conditions_shell_strings_unchanged():
    fake = ReviewFake([
        {"criterion_id": "C1", "met": True, "evidence_ids": ["P1"]},
        {"criterion_id": "C2", "met": False, "note": "缺样本量口径"},
    ])
    assert review_conditions(fake, CONTENT, [
        "正文包含上线后回滚预案一节", "写明达标结论的最低样本量",
    ]) == ["写明达标结论的最低样本量（缺样本量口径）"]


def test_b1_review_conditions_missing_and_duplicate_strings():
    fake = ReviewFake([{"criterion_id": "C1", "met": True, "evidence_ids": ["P1"]}])
    failures = review_conditions(fake, CONTENT, ["条件一", "条件二"])
    assert failures == ["条件二（评审缺失或重复）"]
```

- [ ] **Step 2: 跑失败**：`python -m pytest src/code/plan_loop_agent/tests/test_review_structured.py -q` → ImportError
- [ ] **Step 3: 实现**：review.py 中把 `review_conditions` 的请求与判定主体抽成 `review_requirements`（findings 转 `CriterionReview`，failure_kind 按 `met/未命中/缺失重复/非法 evidence/absence_ok` 分类，`content_fingerprint = stable_signature(content)`），`review_conditions` 变薄壳：调 `review_requirements` 后按原字符串模板折叠（未知 ID 行、`f"{condition}（评审缺失或重复）"`、`f"{condition}（{note or '未满足'}）"`、`f"{condition}（使用了不存在的正文片段）"`、absence 放行、`f"{condition}（引文无法在正文中定位）"`——顺序与现在完全一致）。`from .contracts import CriterionReview, stable_signature`。
- [ ] **Step 4: 全量测试**（4 个旧调用方回归：loop/pipeline/plan_mode/task_board 的 review 相关用例必须零改动全过）
- [ ] **Step 5: Commit** `B1 review 结构化入口：review_requirements 逐准则裁决+内容指纹，review_conditions 改旧壳`

---

### Task 4: plan_mode 契约接线 + 会话注册表 + 三态 + revision

**Files:**
- Modify: `src/code/plan_loop_agent/contracts.py`（AskUserItem += `requirement_id=""`、`field=""`）
- Modify: `src/code/plan_loop_agent/plan_mode.py`
- Modify: `src/code/plan_loop_agent/plan_mode.py` 的 `PLAN_SPEC`（加两个可选键）
- Test: `src/code/plan_loop_agent/tests/test_p1_contracts_plan.py`（追加）

**Interfaces:**
- `AskUserItem.requirement_id/field`（默认空串，旧 fixture 不受影响）
- `PLAN_SPEC` += `"requirement_ops"`、`"stage_ops"` 两个 required=False 条目；`ensure` 列表不变
- `PlanModeSession` 新属性：`requirements: list[Requirement]`、`stages: list[PlanStage]`、`pending_gaps: list[PendingGap]`、`answer_sources: list[AnswerSource]`、`revision: int`（resume 透传）
- `PlanModeSession.plan_state` property（plan_ready/plan_pending/plan_stopped，派生口径与 pipeline 现状完全一致）

- [ ] **Step 1: 失败测试**（追加）

```python
# ---------- B1/Plan：字段级澄清定位与三态 ----------

def test_b1_ask_user_item_optional_requirement_fields():
    item = AskUserItem(question="达标结论需要的最低样本量是多少？",
                       suggestion=[Suggestion(suggest_answer="300", suggest_reason="常见口径", recommand=True)],
                       requirement_id="R5", field="minimum_sample_size")
    assert item.requirement_id == "R5" and item.field == "minimum_sample_size"
    old = AskUserItem(question="q", suggestion=[Suggestion(suggest_answer="a", suggest_reason="r")])
    assert old.requirement_id == "" and old.field == ""


def test_b1_plan_round_output_tolerates_new_ops_keys():
    out = PlanRoundOutput.model_validate({
        "edit_plan_draft_ops": [], "is_plan_completed": True, "ask_user": [],
        "requirement_ops": [{"action": "add", "text": "至少 80% 通过"}],
    })
    assert out.requirement_ops[0].action == "add" and out.stage_ops == []
    # 旧 fixture（无新键）不受影响
    old = PlanRoundOutput.model_validate({"edit_plan_draft_ops": [], "is_plan_completed": True})
    assert old.requirement_ops == []


def test_b1_session_registry_fields_and_plan_state(tmp_path):
    from src.code.plan_loop_agent.contracts import Requirement
    from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE

    class DoneFake:
        progress = None
        def request(self, **kwargs):
            return {"edit_plan_draft_ops": [], "is_plan_completed": True, "ask_user": []}

    session = PlanModeSession("做方案", DoneFake(), template=PRODUCT_DESIGN_TEMPLATE)
    assert session.requirements == [] and session.revision == 1
    assert session.plan_state == "plan_pending"   # 未完成 → pending
    session.requirements.append(Requirement(id="R1", text="覆盖原文范围", status="assumed"))
    ctx = session.context(PRODUCT_DESIGN_TEMPLATE)
    assert ctx.requirements[0].id == "R1" and ctx.revision == 1
    assert ctx.schema_version == 1
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**：
  - contracts：`AskUserItem` 加两字段（`why` 行后）。
  - plan_mode imports 加 `AnswerSource, PendingGap, PlanStage, Requirement, RequirementOp, StageOp`；`PLAN_SPEC` 加：
    ```python
    "requirement_ops": ([dict], "需求条款提议：action(add|update|confirm|assume)/id/text/kind/status/severity/measure/source_refs/field/field_value", False),
    "stage_ops": ([dict], "阶段提议：action(add|update)/id/purpose/requirement_ids/depends_on/expected_artifacts/exit_criteria", False),
    ```
  - `PlanModeSession.__init__`（`self.had_rejected_ops` 行前后区域）加：
    ```python
    self.revision = resume.revision if resume else 1
    self.requirements = [r.model_copy(deep=True) for r in resume.requirements] if resume else []
    self.stages = [s.model_copy(deep=True) for s in resume.stages] if resume else []
    self.pending_gaps = [g.model_copy(deep=True) for g in resume.pending_gaps] if resume else []
    self.answer_sources = [a.model_copy(deep=True) for a in resume.answer_sources] if resume else []
    ```
  - `plan_state` property（加在 `_confirm` 前）：
    ```python
    @property
    def plan_state(self) -> str:
        if self.confirmation == "stop":
            return "plan_stopped"
        ready = not (self.failure_reason or self.open_items or self.answers_pending) \
            and self.confirmation not in ("stop", "modify")
        return "plan_ready" if ready else "plan_pending"
    ```
  - `context()` 填新字段：构造 PlanContext 后 `context.schema_version = 1; context.revision = self.revision; context.requirements = self.requirements; context.stages = self.stages; context.pending_gaps = self.pending_gaps; context.answer_sources = self.answer_sources; context.plan_state = self.plan_state`（直接用构造参数亦可）。
- [ ] **Step 4: 全量测试过**
- [ ] **Step 5: Commit** `B1 Plan 契约接线：字段级澄清定位、requirement/stage ops、会话注册表与三态`

---

### Task 5: 独立准备度函数 readiness_issues + 三处接线

**Files:**
- Modify: `src/code/plan_loop_agent/plan_mode.py`
- Test: `src/code/plan_loop_agent/tests/test_readiness_b1.py`（新建）

**Interfaces:**
- Produces: `readiness_issues(*, draft, requirements=(), stages=(), pending_gaps=(), unanswered_critical=frozenset()) -> list[str]`（模块级纯函数）
- `PlanModeSession._readiness_gaps()` 改为调 readiness_issues（requirements/stages/pending_gaps 为空时输出与旧实现逐字相同）
- 接线：step() 完成门（active 模式每轮评估）、context()（active 时 issues→open_items 且 ready=False）、N9 收口（active 时 open_items=issues）

- [ ] **Step 1: 失败测试**（新建）

```python
"""B1：独立准备度函数——五维责任阶段检查与缺口条目；opt-in 生效。"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    PendingGap, PlanDraft, PlanStage, Requirement,
)
from src.code.plan_loop_agent.plan_mode import readiness_issues


def test_b1_readiness_legacy_sections_and_critical_questions():
    draft = PlanDraft(entries={"goal": {"目标": "做自助借书方案"}})
    issues = readiness_issues(draft=draft, unanswered_critical={"样本量是多少？"})
    assert issues == [
        "计划需要明确范围",
        "计划需要明确验收",
        "关键问题待回答：样本量是多少？",
    ]


def test_b1_readiness_requirement_needs_responsible_stage():
    draft = PlanDraft(entries={"goal": {"目标": "x", "范围": "y", "验收": "z"}})
    reqs = [Requirement(id="R4", text="80% 通过", kind="acceptance", status="confirmed")]
    assert readiness_issues(draft=draft, requirements=reqs) == ["需求 R4 缺少责任阶段"]
    stages = [PlanStage(id="S1", purpose="试点设计", requirement_ids=["R4"])]
    assert readiness_issues(draft=draft, requirements=reqs, stages=stages) == []


def test_b1_readiness_stage_refs_and_dag_and_pending_gaps():
    draft = PlanDraft(entries={"goal": {"目标": "x", "范围": "y", "验收": "z"}})
    stages = [
        PlanStage(id="S1", purpose="a", requirement_ids=["R9"]),
        PlanStage(id="S2", purpose="b", depends_on=["S9"]),
    ]
    gaps = [PendingGap(requirement_id="R5", field="minimum_sample_size", blocks="结论")]
    issues = readiness_issues(draft=draft, stages=stages, pending_gaps=gaps)
    assert "阶段 S1 引用未知需求 R9" in issues
    assert "阶段 S2 依赖未知阶段：S9" in issues
    assert "待补字段：R5.minimum_sample_size（影响 结论）" in issues
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**（plan_mode.py；`readiness_issues` 放 `rank_gaps` 后）：

```python
def readiness_issues(*, draft: PlanDraft, requirements=(), stages=(),
                     pending_gaps=(), unanswered_critical=frozenset()) -> list[str]:
    """B1 独立准备度检查（§5.4）：目标/范围/验收覆盖 + 关键问题 + 条款责任阶段 + 阶段引用 + 待补字段。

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
        if r.severity == "required" and r.status != "open" and stages and r.id not in covered:
            issues.append(f"需求 {r.id} 缺少责任阶段")
    issues.extend(
        f"待补字段：{g.requirement_id}.{g.field}" + (f"（影响 {g.blocks}）" if g.blocks else "")
        for g in pending_gaps
    )
    return list(dict.fromkeys(issues))
```

- `_readiness_gaps` 改为：
  ```python
  def _readiness_gaps(self) -> list[str]:
      if not (self.strict_completion or self.had_rejected_ops):
          return []
      return readiness_issues(
          draft=self.draft, requirements=self.requirements, stages=self.stages,
          pending_gaps=self.pending_gaps, unanswered_critical=self.unanswered_critical,
      )
  ```
- 新增会话级包装（供 step/context/N9 使用）：
  ```python
  def _active_readiness(self) -> list[str]:
      """B1：strict 或已存在结构化条款时启用；否则返回空（默认路径零变化）。"""
      if not (self.strict_completion or self.requirements):
          return []
      return readiness_issues(
          draft=self.draft, requirements=self.requirements, stages=self.stages,
          pending_gaps=self.pending_gaps, unanswered_critical=self.unanswered_critical,
      )
  ```
- step() 完成门（L520 区域）：`gaps = self._readiness_gaps()` → `gaps = self._active_readiness() or self._readiness_gaps()`；
  且在 ops 应用后（L518 之后）加 active 每轮评估：
  ```python
  if not output.is_plan_completed:
      active_gaps = self._active_readiness()
      if active_gaps:
          self.corrections = list(dict.fromkeys([*self.corrections, *active_gaps]))
  ```
  （active 模式下未完成声明也按实际草稿评估——spec §6.2。）
- context()：构造后、拼 constraints 前：
  ```python
  active_issues = self._active_readiness()
  if active_issues:
      context.open_items = list(dict.fromkeys([*context.open_items, *active_issues]))
      context.ready = False
  ```
- N9 收口（L490-499）：`self.completed = True` 前加：
  ```python
  active_issues = self._active_readiness()
  if active_issues:
      self.open_items = list(self.open_items) + active_issues
  ```
- [ ] **Step 4: 全量测试**（test_v02_features.py N9 相关用例如变化 → 按 §5.7 白名单逐条记录，预期 ≤3 处）
- [ ] **Step 5: Commit** `B1 独立准备度：readiness_issues 五维检查，step/context/N9 三处 opt-in 接线`

---

### Task 6: requirement/stage ops 应用 + 答复回填 + revision + 预算重估 + 重复追问阻塞

**Files:**
- Modify: `src/code/plan_loop_agent/plan_mode.py`
- Test: `src/code/plan_loop_agent/tests/test_plan_ops_b1.py`（新建）

**Interfaces:**
- Produces（模块级纯函数，供 step 与测试用）:
  - `apply_requirement_ops(requirements: list[Requirement], ops: list[RequirementOp], *, user_confirmed: bool) -> tuple[list[str], list[str]]`（返回 (applied_notes, rejections)；add 程序分配 R-id；update/confirm/assume 引用校验；confirm 需 user_confirmed）
  - `apply_stage_ops(stages: list[PlanStage], ops: list[StageOp]) -> tuple[list[str], list[str]]`
- `PlanModeSession.step()`：ops 应用后调上述函数；`applied` 含条款/阶段接受数；revision 单点递增；budget 自适应重估；同问题连续 2 次无新答复 → 阻塞退出

- [ ] **Step 1: 失败测试**（新建）

```python
"""B1：需求/阶段提议应用、答复回填、版本递增、预算重估、重复追问阻塞。"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    Requirement, RequirementMeasure, RequirementOp, StageOp,
)
from src.code.plan_loop_agent.plan_mode import (
    PlanModeSession, apply_requirement_ops, apply_stage_ops,
)


def test_b1_apply_requirement_ops_add_assigns_ids_and_defaults():
    reqs: list[Requirement] = []
    applied, rejected = apply_requirement_ops(reqs, [
        RequirementOp(action="add", text="至少 80% 的首次夜间到访者自助借书",
                      kind="acceptance", source_refs=["clarification:Q2"],
                      measure=RequirementMeasure(operator=">=", value=80, unit="%")),
    ], user_confirmed=False)
    assert not rejected and len(applied) == 1
    assert reqs[0].id == "R1" and reqs[0].status == "assumed"   # 澄清来源默认 assumed
    applied2, _ = apply_requirement_ops(reqs, [
        RequirementOp(action="add", text="不改借阅系统", source_refs=["user_text"])],
        user_confirmed=False)
    assert reqs[1].id == "R2" and reqs[1].status == "confirmed"  # 原文明确条款可直接确认


def test_b1_apply_requirement_ops_update_confirm_rules():
    reqs = [Requirement(id="R1", text="80% 通过", status="assumed")]
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="confirm", id="R1")], user_confirmed=False)
    assert rejected and reqs[0].status == "assumed"        # 无用户确认不得提升
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="confirm", id="R1")], user_confirmed=True)
    assert not rejected and reqs[0].status == "confirmed"
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R9", text="x")], user_confirmed=True)
    assert rejected and "R9" in rejected[0]
    applied, rejected = apply_requirement_ops(
        reqs, [RequirementOp(action="update", id="R1", field="measure.denominator",
                             field_value="试点期间首次夜间到访者")], user_confirmed=False)
    assert not rejected and reqs[0].measure.denominator == "试点期间首次夜间到访者"


def test_b1_apply_stage_ops_ids_and_updates():
    stages: list[PlanStage] = []
    applied, rejected = apply_stage_ops(stages, [
        StageOp(action="add", purpose="定义范围与交接", requirement_ids=["R1"],
                expected_artifacts=["scope"], exit_criteria=["范围与工件契约成文"])])
    assert not rejected and stages[0].id == "S1"
    applied, rejected = apply_stage_ops(stages, [
        StageOp(action="update", id="S1", purpose="定义范围、交接与验收")])
    assert not rejected and stages[0].purpose.startswith("定义范围")


def test_b1_session_revision_increments_on_accepted_ops():
    from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE

    class Fake:
        progress = None
        def __init__(self, outputs):
            self.outputs = outputs
        def request(self, **kwargs):
            import json
            raw = self.outputs.pop(0)
            return raw if isinstance(raw, dict) else json.loads(raw)

    session = PlanModeSession("做方案", Fake([
        {"edit_plan_draft_ops": [{"action": "add", "target_id": "goal",
                                  "content": {"目标": "可交付"}}],
         "is_plan_completed": False, "ask_user": [],
         "requirement_ops": [{"action": "add", "text": "覆盖原文范围",
                              "source_refs": ["user_text"]}]},
        {"edit_plan_draft_ops": [], "is_plan_completed": True, "ask_user": []},
    ]), template=PRODUCT_DESIGN_TEMPLATE)
    session.step(lambda questions: {})
    assert session.revision == 2                       # 1 条 op + 1 条条款 = 仍只递增 1/轮
    assert session.requirements[0].id == "R1"
    session.step(lambda questions: {})
    assert session.revision == 2                       # 无接受修改不再递增
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**（plan_mode.py 模块级函数 + session 接线）：

```python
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


def apply_requirement_ops(requirements, ops, *, user_confirmed: bool):
    """§5.2：程序检查目标与字段，应用有效项，保留被拒项的具体原因。"""
    applied: list[str] = []
    rejections: list[str] = []
    by_id = {r.id: r for r in requirements}
    for op in ops:
        try:
            if op.action == "add":
                status = "confirmed" if any(
                    ref.startswith(("user_text", "material:")) for ref in op.source_refs
                ) else "assumed"          # 原文明确条款可直接确认；模型推导默认 assumed
                requirement = Requirement(
                    id=next_requirement_id(requirements), text=op.text.strip(),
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
            elif op.action == "assume":
                requirement.status = "assumed"
                applied.append(f"需求 {op.id} 已按假设收口")
            elif op.field:                # update 定位子字段
                if op.field.startswith("measure."):
                    if requirement.measure is None:
                        requirement.measure = RequirementMeasure()
                    setattr(requirement.measure, op.field.removeprefix("measure."),
                            op.field_value)
                elif op.field == "text":
                    requirement.text = op.field_value or requirement.text
                else:
                    rejections.append(f"需求 {op.id} 未知字段 {op.field}")
                    continue
                applied.append(f"需求 {op.id}.{op.field} 已回填")
            else:                          # 整条 update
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
        except (ValueError, AttributeError) as exc:
            rejections.append(f"需求提议未应用（{op.action} {op.id}）：{exc}")
    return applied, rejections


def apply_stage_ops(stages, ops):
    applied: list[str] = []
    rejections: list[str] = []
    by_id = {s.id: s for s in stages}
    for op in ops:
        if op.action == "add":
            stage = PlanStage(
                id=next_stage_id(stages), purpose=op.purpose.strip(),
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
```

session.step() 接线（ops 应用、`self._tell(f"✓ 第 {round_no} 轮…")` 之前）：

```python
user_confirmed = any(
    source.kind == "user" for source in self.answer_sources
) or bool(self.clarified)
req_applied, req_rejected = apply_requirement_ops(
    self.requirements, list(output.requirement_ops), user_confirmed=user_confirmed)
stage_applied, stage_rejected = apply_stage_ops(self.stages, list(output.stage_ops))
self.pending_gaps = [g for g in self.pending_gaps
                     if g.requirement_id not in {r.id for r in self.requirements}]
for note in (*req_rejected, *stage_rejected):
    self.corrections.append(note)
accepted_changes = applied + len(req_applied) + len(stage_applied)
if accepted_changes:
    self.revision += 1
```

（`applied` 为既有草稿接受数变量；corrections 追加放在既有 corrections 组装之后。）

预算重估（`self.rounds.append(output)` 后）：

```python
if self.adaptive_budget:
    needed = 2 + sum(1 for g in rank_gaps(self.frame) if g.score >= 2 or g.must_ask) \
        + (1 if self.pending_gaps or self.answers_pending else 0) \
        + (1 if self.corrections else 0)
    self.max_rounds = min(SESSION_ROUND_CAP, max(self.max_rounds, len(self.rounds) + needed))
```

模块常量 `SESSION_ROUND_CAP = 8`（`plan_round_budget` 附近）。

重复追问阻塞（ask 分支，记录后）：

```python
# __init__：self.ask_repeat_counts: dict[str, int] = {}
normalized = re.sub(r"\s+", "", q.question)
if not answer:
    self.ask_repeat_counts[normalized] = self.ask_repeat_counts.get(normalized, 0) + 1
    if self.ask_repeat_counts[normalized] >= 2:
        self.open_items = list(dict.fromkeys(
            [*self.open_items, f"重复追问无新证据，已阻塞：{q.question}"]))
        self.completed = True
        self._tell(f"⛔ 同一问题连续无新答复，保存阻塞原因并退出：{q.question[:40]}")
```

（放在 ask 分支 `else:` 空答复路径的开头；阻塞时不再走假设收口。）

- [ ] **Step 4: 全量测试过**
- [ ] **Step 5: Commit** `B1 需求/阶段提议应用与答复回填、revision 单点递增、预算重估、重复追问阻塞`

---

### Task 7: task_board 条款引用校验 + 覆盖检查 + payload 扩展

**Files:**
- Modify: `src/code/plan_loop_agent/task_board.py`
- Test: `src/code/plan_loop_agent/tests/test_split_refs_b1.py`（新建）

**Interfaces:**
- `_DraftTask` += `stage_id=""`、`requirement_ids=[]`、`acceptance_items=[AcceptanceItem]`、`input_refs=[]`
- `_SPLIT_SPEC.tasks` 描述追加新可选字段说明
- Produces: `_validate_requirement_refs(drafts, plan) -> None`（抛 ValueError，消息含 R/S ID 与任务标题）；`_assign_acceptance_ids(tasks)`（T{n}-A{i}）
- `split_tasks()` += `target_stages: tuple[str, ...] | None = None`、`current_board: TaskBoard | None = None`（占位钩子，第一批仅签名）
- payload：`plan.requirements` 非空时追加 `【需求条款（来源编号）】` 与 `【阶段与工件】` 分节（追加在既有分节之后，不改既有前缀）

- [ ] **Step 1: 失败测试**（新建）

```python
"""B1：拆解引用校验、需求覆盖检查、payload 条款分节、验收项编号。"""
from __future__ import annotations

import pytest

from src.code.plan_loop_agent.contracts import (
    AcceptanceItem, PlanContext, PlanStage, Requirement,
)
from src.code.plan_loop_agent.task_board import (
    _DraftTask, _assign_acceptance_ids, _validate_requirement_refs,
)
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def _plan_with(requirements, stages=()) -> PlanContext:
    return PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u",
                       document="# 计划", ready=True,
                       requirements=list(requirements), stages=list(stages))


def test_b1_unknown_requirement_ref_rejected_with_ids():
    plan = _plan_with([Requirement(id="R1", text="覆盖原文")])
    bad = [_DraftTask(title="t", deliverable="d", done_when=["c"],
                      result_slot="goal", requirement_ids=["R9"])]
    with pytest.raises(ValueError) as exc:
        _validate_requirement_refs(bad, plan)
    assert "R9" in str(exc.value) and "T1" in str(exc.value)


def test_b1_required_requirement_must_be_covered():
    plan = _plan_with([Requirement(id="R1", text="覆盖原文", severity="required")])
    good = [_DraftTask(title="t", deliverable="d", done_when=["c"],
                       result_slot="goal", requirement_ids=["R1"])]
    _validate_requirement_refs(good, plan)          # 不抛
    bad = [_DraftTask(title="t", deliverable="d", done_when=["c"], result_slot="goal")]
    with pytest.raises(ValueError) as exc:
        _validate_requirement_refs(bad, plan)
    assert "R1" in str(exc.value)


def test_b1_open_or_optional_requirements_not_enforced():
    plan = _plan_with([
        Requirement(id="R1", text="待定样本量", status="open"),
        Requirement(id="R2", text="可选风格", severity="optional"),
    ])
    drafts = [_DraftTask(title="t", deliverable="d", done_when=["c"], result_slot="goal")]
    _validate_requirement_refs(drafts, plan)        # open/optional 不强制覆盖


def test_b1_assign_acceptance_ids_stable_per_task():
    tasks = [__import__("src.code.plan_loop_agent.contracts", fromlist=["Task"]).Task(
        id="T3", title="t", deliverable="d", done_when=["c"], result_slot="s",
        acceptance_items=[AcceptanceItem(text="包含回滚预案", requirement_id="R1"),
                          AcceptanceItem(id="T3-A2", text="分母正确", level="target")])]
    _assign_acceptance_ids(tasks)
    assert [a.id for a in tasks[0].acceptance_items] == ["T3-A1", "T3-A2"]
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**（task_board.py；`_validate_board` 后新增两个函数；`split_tasks` 签名与 payload 扩展）：

```python
def _validate_requirement_refs(drafts: list[_DraftTask], plan: PlanContext) -> None:
    """§6.1 程序校验引用并检查必需需求覆盖（仅 plan.requirements 非空时生效）。"""
    if plan is None or not plan.requirements:
        return
    req_ids = {r.id for r in plan.requirements}
    stage_ids = {s.id for s in plan.stages}
    covered: set[str] = set()
    for index, d in enumerate(drafts, start=1):
        label = f"T{index} {d.title}"
        for rid in d.requirement_ids:
            if rid not in req_ids:
                raise ValueError(f"{label} 引用未知需求 {rid}")
        if d.stage_id and d.stage_id not in stage_ids:
            raise ValueError(f"{label} 引用未知阶段 {d.stage_id}")
        covered.update(d.requirement_ids)
    for r in plan.requirements:
        if r.severity == "required" and r.status != "open" and r.id not in covered:
            raise ValueError(f"必需需求 {r.id} 无任务负责（{r.text[:40]}）")


def _assign_acceptance_ids(tasks) -> None:
    for task in tasks:
        for index, item in enumerate(task.acceptance_items, start=1):
            if not item.id:
                item.id = f"{task.id}-A{index}"
```

- `_SplitOutput`/`_SPLIT_SPEC`：`tasks` 描述追加 ` / stage_id(str，可空) / requirement_ids(list[str]) / acceptance_items(list[{text, requirement_id, level(minimum|target), check_mode}]) / input_refs(list[str])`。
- `_DraftTask` += 四字段（`decision_ids` 后；`acceptance_items: list[AcceptanceItem] = Field(default_factory=list)`）。
- `split_tasks` 签名追加两个占位参数（keyword-only，默认 None，docstring 注明第三批启用）。
- payload（`decisions` 段后、重试循环前）：

```python
if plan is not None and plan.requirements:
    req_lines = []
    for r in plan.requirements:
        measure = ""
        if r.measure is not None:
            parts = [f"{r.measure.operator}{r.measure.value}{r.measure.unit}".strip(),
                     f"分母：{r.measure.denominator}" if r.measure.denominator else "",
                     f"计时点：{r.measure.observation_point}" if r.measure.observation_point else "",
                     f"来源：{r.measure.evidence_source}" if r.measure.evidence_source else ""]
            measure = "（" + "，".join(p for p in parts if p) + "）"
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
                     + "\n任务可用 stage_id 标注所属阶段；第一阶段之外的任务应引用上游任务产出。")
```

- 校验接线（`_validate_board` 调用后、required_slots 检查前）：`_validate_requirement_refs(drafts, plan)`；任务构造处 `Task(...)` 追加 `stage_id=d.stage_id, requirement_ids=list(d.requirement_ids), acceptance_items=[a.model_copy(deep=True) for a in d.acceptance_items], input_refs=list(d.input_refs)`；`_merge_same_slot` 合并 update 追加 `"stage_id": base.stage_id or d.stage_id, "requirement_ids": list(dict.fromkeys([*base.requirement_ids, *d.requirement_ids])), "acceptance_items": [*base.acceptance_items, *d.acceptance_items], "input_refs": sorted(set(base.input_refs) | set(d.input_refs))`。返回前：`_assign_acceptance_ids(board.tasks)`。

- [ ] **Step 4: 全量测试过**
- [ ] **Step 5: Commit** `B1 拆解条款引用：R/S 引用校验、必需需求覆盖、payload 条款分节、验收项编号`

---

### Task 8: 逐条款复核 + SplitValidationError + measure 数值核对

**Files:**
- Modify: `src/code/plan_loop_agent/task_board.py`
- Test: `src/code/plan_loop_agent/tests/test_split_handoff_b1.py`（新建）

**Interfaces:**
- Produces: `class SplitValidationError(RuntimeError)`（`.gaps: list[dict]`，每项 `{requirement_id, task_id, reason}`）；`_check_board_handoff(board, plan, requester)` 无结构化条款时行为逐字不变；有条款时逐需求构造检查条件并返回结构化 (failures, structured_gaps)
- measure 数值核对：confirmed 且 measure.value 非空的条款，其负责任务的 done_when/deliverable/acceptance_items 文本必须出现该数值 token，否则结构化缺口 `{requirement_id, task_id, reason:"measure 未在任务中呈现"}`

- [ ] **Step 1: 失败测试**（新建）

```python
"""B1：逐条款复核、结构化拆解缺口、measure 数值程序核对。"""
from __future__ import annotations

import pytest

from src.code.plan_loop_agent.contracts import (
    PlanContext, Requirement, RequirementMeasure, Task, TaskBoard,
)
from src.code.plan_loop_agent.task_board import (
    SplitValidationError, _check_measure_surface, _requirements_handoff_conditions,
)
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def _board_with(text: str, requirement_ids=("R4",)) -> TaskBoard:
    task = Task(id="T1", title="试点设计", deliverable=text, done_when=[text],
                result_slot="acceptance", requirement_ids=list(requirement_ids))
    return TaskBoard(tasks=[task])


def _plan_with_measure() -> PlanContext:
    return PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u", document="# c",
                       requirements=[Requirement(
                           id="R4", text="至少 80% 的首次夜间到访者无需人工协助完成自助借书",
                           kind="acceptance", status="confirmed",
                           measure=RequirementMeasure(operator=">=", value=80, unit="%"))])


def test_b1_measure_surface_missing_is_gap_present_ok():
    plan = _plan_with_measure()
    gaps = _check_measure_surface(_board_with("写清楚试点目标"), plan)
    assert gaps == [{"requirement_id": "R4", "task_id": "T1",
                     "reason": "measure 未在任务中呈现"}]
    assert _check_measure_surface(_board_with("达到 80% 通过率"), plan) == []


def test_b1_handoff_conditions_include_measure_details():
    plan = _plan_with_measure()
    conditions = _requirements_handoff_conditions(_board_with("达到 80% 通过率"), plan)
    assert conditions and all("R4" in c for c in conditions)
    assert any("分母" in c for c in conditions)


def test_b1_split_validation_error_carries_gaps():
    exc = SplitValidationError("拆任务失败", gaps=[
        {"requirement_id": "R4", "task_id": "T1", "reason": "measure 未在任务中呈现"}])
    assert isinstance(exc, RuntimeError) and exc.gaps[0]["requirement_id"] == "R4"
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**（task_board.py）：

```python
class SplitValidationError(RuntimeError):
    """拆解失败携带可定位的结构化缺口（§6.1 第 4 条）。继承 RuntimeError 保持旧捕获。"""

    def __init__(self, message: str, gaps: list[dict] | None = None) -> None:
        super().__init__(message)
        self.gaps = list(gaps or [])


def _check_measure_surface(board: TaskBoard, plan: PlanContext) -> list[dict]:
    """§6.1 第 3 条：数字字段已有结构化形式时程序检查精确值（confirmed 条款）。"""
    gaps: list[dict] = []
    for requirement in plan.requirements:
        if requirement.measure is None or requirement.measure.value is None \
                or requirement.status != "confirmed":
            continue
        token = str(int(requirement.measure.value)) if float(
            requirement.measure.value).is_integer() else str(requirement.measure.value)
        for task in board.tasks:
            if requirement.id not in task.requirement_ids:
                continue
            surface = "\n".join([task.deliverable, *task.done_when,
                                 *[item.text for item in task.acceptance_items]])
            if token in surface or (requirement.measure.unit
                                    and f"{token}{requirement.measure.unit}" in surface):
                break
        else:
            owner = next((t.id for t in board.tasks
                          if requirement.id in t.requirement_ids), "")
            gaps.append({"requirement_id": requirement.id, "task_id": owner,
                         "reason": "measure 未在任务中呈现"})
    return gaps


def _requirements_handoff_conditions(board: TaskBoard, plan: PlanContext) -> list[str]:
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
```

- `_check_board_handoff` 重构：`plan.requirements` 非空时 `conditions = _requirements_handoff_conditions(board, plan)`（保留原 2 条全局条件追加其后），context 不变；调用 `review_requirements`（改 import），折叠 failures 为字符串返回（外层重试消息格式不变）。重试耗尽抛错处（L505）改为：`raise SplitValidationError(f"拆任务在 {max_attempts} 次尝试后仍未通过校验门: {last_error}", gaps=last_structured_gaps)`——`last_structured_gaps` 在每次 ValueError 时由 `_check_measure_surface` + 需求覆盖错误解析更新（简单实现：except 分支里 `last_structured_gaps = _check_measure_surface(board, plan) if (plan is not None and plan.requirements and 'board' in dir()) else []`——改为在校验段维护局部变量 `structured_gaps`，重试循环开头置 `[]`，measure 检查后赋值）。拆解成功路径：`_check_measure_surface(board, plan)` 非空 → `raise ValueError(f"条款数值未呈现: {[g['requirement_id'] for g in gaps]}")`（进重试循环）。
- [ ] **Step 4: 全量测试过**
- [ ] **Step 5: Commit** `B1 逐条款复核与结构化拆解缺口：SplitValidationError、measure 数值程序核对`

---

### Task 9: loop 裁决附证据 + payload 条款过滤 + persist_callback

**Files:**
- Modify: `src/code/plan_loop_agent/loop.py`
- Test: `src/code/plan_loop_agent/tests/test_loop_evidence_b1.py`（新建）

**Interfaces:**
- `verify()` += keyword-only `requirements: list[Requirement] | None = None`（默认 None，外部调用方零改动）；review_with_evidence 路径改调 `review_requirements`，verdict 附 `findings` 与 `content_fingerprint`，feedback 字符串保持现状（旧壳折叠）
- `TaskBoardLoop.__init__` += `persist: Callable[[TaskBoard], None] | None = None`；run() 提交/阻塞后调用，异常捕获为 warnings 不上抛
- `_payload()`：`task.requirement_ids` 且 `board.plan.requirements` 非空时，`【计划书】` 块替换为 `【本任务相关需求条款】`（上下文压缩，§7.1）
- run() pass 分支：`board.requirement_reviews` 追加 `TaskReviewResult`（findings 非空时）

- [ ] **Step 1: 失败测试**（新建）

```python
"""B1：loop 裁决附逐项证据、payload 条款过滤、persist 回调与落盘失败容忍。"""
from __future__ import annotations

from src.code.plan_loop_agent.contracts import (
    PlanContext, Requirement, Task, TaskBoard,
)
from src.code.plan_loop_agent.loop import TaskBoardLoop, verify
from src.code.plan_loop_agent.loop import GenerationOutput
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def test_b1_verify_attaches_findings_with_review_fake():
    class ReviewFake:
        progress = None
        def request(self, **kwargs):
            return {"findings": [{"criterion_id": "C1", "met": True,
                                  "evidence_ids": ["P1"], "note": ""}]}

    task = Task(id="T1", title="t", deliverable="d", done_when=["正文包含回滚预案"],
                result_slot="s", review_with_evidence=True,
                minimum_done_when=["正文包含回滚预案"])
    output = GenerationOutput(content="正文包含回滚预案一节" + "补" * 130,
                              self_check=[{"criterion": "c", "met": True, "note": "n"}])
    verdict = verify(task, output, requester=ReviewFake(), context="ctx",
                     section_title="验收")
    assert verdict.kind == "pass"
    assert verdict.findings and verdict.findings[0].criterion_id == "C1"
    assert verdict.content_fingerprint


def test_b1_payload_uses_requirement_clauses_when_available():
    class NoopRequester:
        progress = None
        def request(self, **kwargs):
            raise AssertionError("不应发请求")

    plan = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u",
                       document="# 计划", requirements=[
                           Requirement(id="R1", text="覆盖原文范围", status="confirmed")])
    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="goal",
                requirement_ids=["R1"])
    board = TaskBoard(tasks=[task], plan=plan)
    loop = TaskBoardLoop(board, NoopRequester(), plan_document="# 计划全文")
    payload = loop._payload(task)
    assert "【本任务相关需求条款】" in payload and "R1" in payload
    assert "【计划书】" not in payload          # 条款模式下不再传整份计划书


def test_b1_persist_callback_called_and_failure_tolerated():
    from src.code.plan_loop_agent.contracts import ReviewVerdict

    class SeqRequester:
        progress = None
        def __init__(self):
            self.calls = 0
        def request(self, **kwargs):
            self.calls += 1
            return {"content": "内容" * 80, "summary": "概要",
                    "self_check": [{"criterion": "c", "met": True, "note": "n"}],
                    "need_info": "", "need_info_default": ""}

    task = Task(id="T1", title="t", deliverable="d", done_when=["c"], result_slot="s")
    board = TaskBoard(tasks=[task])
    calls: list[str] = []

    def persist(b):
        calls.append("persist")
        raise OSError("disk full")            # 第一次失败

    loop = TaskBoardLoop(board, SeqRequester(), persist=persist)
    report = loop.run()
    assert task.status == "done"
    assert calls == ["persist"]               # 被调用且异常未上抛
    assert report.finished_reason == "slots_filled"
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**（loop.py）：
  - imports 加 `CriterionReview（不需要）…` 实际需要：`from .contracts import TaskReviewResult` 与 `from .contracts import Requirement`（类型标注用）；`from .review import review_conditions, review_requirements`（review_conditions 保留给非结构化路径？统一改用 review_requirements + 折叠——直接调 review_requirements，失败消息用旧模板拼接）。
  - `verify()` 签名加 `requirements: list[Requirement] | None = None`；`review_with_evidence` 分支：
    ```python
    try:
        outcome = review_requirements(requester, manuscript, minimum, context=context)
        minimum_failures = review_conditions_shim  # 见下
    ```
    具体做法：minimum 线用 `review_requirements`；`failures = review_conditions(requester, manuscript, minimum, context=context)` 改为从 outcome 折叠（把 review.py 的折叠逻辑暴露为 `fold_failures(outcome, conditions)` 供复用——review.py 增加 `fold_failures`，review_conditions 内部也用它）；目标线仍可走 review_conditions（或 review_requirements + fold）。verdict 构造处附 `findings=outcome.findings, content_fingerprint=outcome.content_fingerprint`；pass 分支 `ReviewVerdict(kind="pass", feedback=..., findings=outcome.findings, content_fingerprint=outcome.content_fingerprint)`。
  - `TaskBoardLoop.__init__` += `persist: Callable[[TaskBoard], None] | None = None` 参数与 `self.persist = persist`、`self.warnings: list[str] = []`。
  - run() pass 分支写槽位后：
    ```python
    if verdict.findings:
        self.board.requirement_reviews.append(TaskReviewResult(
            task_id=task.id, verdict="pass", findings=list(verdict.findings),
            content_fingerprint=verdict.content_fingerprint, note=verdict.feedback))
    if self.persist is not None:
        try:
            self.persist(self.board)
        except Exception as exc:   # noqa: BLE001——落盘失败不炸回路（§7.3 最后有效快照）
            self.warnings.append(f"快照落盘失败：{exc}")
            self.persist = None     # 防止每次重试都失败刷屏
    ```
  - blocked 收口分支同样调 persist（包同一 try）。
  - `_payload()`：`【计划书】` 块前插入条件分支：
    ```python
    plan_reqs = (self.board.plan.requirements if self.board.plan else [])
    related = [r for r in plan_reqs if r.id in task.requirement_ids] \
        if task.requirement_ids else []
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
        ... 原计划书块 ...
    ```
- [ ] **Step 4: 全量测试过**
- [ ] **Step 5: Commit** `B1 Loop 裁决附逐项证据：verify 关键字参数扩展、payload 条款过滤、persist 回调`

---

### Task 10: pipeline/demo 接线：原子写 adoption、版本读取、split_failed 结构化缺口、缺口文件默认落盘、document_edited、入口预检

**Files:**
- Modify: `src/code/plan_loop_agent/pipeline.py`（`_write_gap_file`→atomic、delivery 段、`_split_failed_result`、demo 读取）
- Modify: `src/code/plan_loop_agent/demo.py`（`_write_plan`/board 写盘→atomic；`_read_plan` document_edited；split 阶段捕获 SplitValidationError 落结构化缺口）
- Modify: `src/code/plan_loop_agent/plan_mode.py`（`save_frame`→atomic_write_json）
- Test: `src/code/plan_loop_agent/tests/test_pipeline_b1.py`（新建）
- 先读 `pipeline.py:700-808`（交付段）再动手

**Interfaces:**
- demo/pipeline 六处直写全部换 `atomic_write_text/atomic_write_json`
- `_read_plan` .md+json 路径：`context.document_edited = document.strip() != context.document.strip()`
- `_split_failed_result`：`exc.gaps` 存在时 `result.extra["split_gaps"] = exc.gaps`
- 缺口文件：交付段 `quality in {"partial","blocked"}` 且有缺口时也落 `*_缺口清单.md`（白名单修订 test_qa_independent 相关断言：仅新增「缺口文件存在」断言，不改交付文档断言）
- 进度行：plan 结束后 `progress(f"◈ 计划状态：{session.plan_state}；缺口 {len(context.open_items)} 项")`（progress 存在时）

- [ ] **Step 1: 失败测试**（新建）

```python
"""B1：pipeline/demo 接线——原子写、document_edited、split 结构化缺口、缺口默认落盘。"""
from __future__ import annotations

from pathlib import Path

from src.code.plan_loop_agent.demo import _read_plan
from src.code.plan_loop_agent.pipeline import _split_failed_result  # noqa: F401（存在性）
from src.code.plan_loop_agent.contracts import PlanContext, PlanDraft
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def test_b1_read_plan_marks_document_edited(tmp_path: Path):
    context = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u",
                          document="# 计划\n\n## 目标\n\n原文目标\n")
    md = tmp_path / "计划书.md"
    sidecar = tmp_path / "计划书.json"
    md.write_text("# 计划\n\n## 目标\n\n被手改的目标\n", encoding="utf-8")
    sidecar.write_text(context.model_dump_json(), encoding="utf-8")
    document, loaded = _read_plan(md)
    assert loaded is not None and loaded.document_edited is True
    # 未手改 → False
    md.write_text(context.document, encoding="utf-8")
    _, loaded2 = _read_plan(md)
    assert loaded2.document_edited is False


def test_b1_split_failed_result_carries_structured_gaps():
    from src.code.plan_loop_agent.demo import DOC_TITLE  # noqa: F401
    from src.code.plan_loop_agent.pipeline import _split_failed_result
    from src.code.plan_loop_agent.plan_mode import PlanModeSession

    class Noop:
        progress = None

    session = PlanModeSession("u", Noop())
    result = _split_failed_result(
        user_text="u", draft=PlanDraft(), session=session, plan_document="# c",
        exc=SplitValidationErrorStub(), title="t", allow_partial=False,
        template=None, required=set(), should_info=None, session_id=None,
        frame_dir=None, progress=None,
    )
    assert result.extra["split_gaps"] == [{"requirement_id": "R4", "task_id": "T1",
                                           "reason": "measure 未在任务中呈现"}]


class SplitValidationErrorStub(RuntimeError):
    def __init__(self):
        super().__init__("fail")
        self.gaps = [{"requirement_id": "R4", "task_id": "T1",
                      "reason": "measure 未在任务中呈现"}]
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现**（按 Interfaces 列表逐项改；demo split 阶段 `except (RuntimeError, ValueError)` 分支里 `gaps = getattr(exc, "gaps", [])`，非空时把计划 JSON sidecar 与缺口（含 R/T ID）写到 outputs 并打印，仍 return 1；pipeline 交付段先读 700-808 再改缺口文件条件与进度行）
- [ ] **Step 4: 全量测试**（含白名单修订：test_qa_independent allow_partial=False 断言如需更新，逐条记录到 commit message）
- [ ] **Step 5: Commit** `B1 编排接线：原子写全面替换、document_edited 检测、split 结构化缺口落盘、缺口文件默认写出`
- [ ] **Step 6: 批次收尾**——全量 + 金丝雀测试、图书馆案例离线回归（test_review_structured/_split_refs_b1 覆盖 R4 溯源路径）、更新批次完成报告（含白名单修订清单）

---

## Self-Review 记录

- 覆盖检查：spec §6.1→T1；§6.2 准备度→T5、字段澄清+来源→T4/T6、三态/revision→T4/T6、预算/阻塞→T6；§6.3→T7/T8；§6.4→T3/T9；§6.5→T2/T10；入口表→T10；document_edited→T10；§5.7 白名单→T5/T10。无缺口。
- 占位符：T9/T10 的两处「先读再改」已给出精确范围与规则，非占位。
- 类型一致性：`CriterionReview.failure_kind` 枚举在 T1 定义、T3 使用；`SplitValidationError.gaps` 在 T8 定义、T10 消费；`persist` 在 T9 定义。一致。
