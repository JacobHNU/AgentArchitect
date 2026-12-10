"""11 课：多轮会话的应用级契约——data.json（事实）与 meta.json（元信息）。

- `SessionData`：结构化"事实"——用户约束、方案版本、工具证据、待确认问题；
  存事实，不存模型散文。
- `SessionMeta`：会话"元信息"——这是谁的会话、第几轮、文档在哪；
  不回答业务事实。

两个字段集都 `extra="forbid"`：写入路径上的任何未知字段都会被拒绝，
schema 漂移在保存时报错，而不是静默丢字段。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Requirements(BaseModel):
    """团建需求；模型逐轮补齐，缺失项保持 None，不猜。"""

    model_config = ConfigDict(extra="forbid")

    destination: str | None = Field(default=None, max_length=60, description="目的地")
    origin: str | None = Field(default=None, max_length=60, description="出发地")
    dates: str | None = Field(default=None, max_length=60, description="日期或日期范围")
    people: int | None = Field(default=None, ge=1, le=500, description="人数")
    budget: float | None = Field(default=None, ge=0, description="预算（元）")
    preferences: list[str] = Field(default_factory=list, max_length=10, description="偏好，如 不爬山")


class PlanDraft(BaseModel):
    """当前方案版本：none → draft → final。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["none", "draft", "final"] = "none"
    days: list[dict[str, Any]] = Field(default_factory=list, max_length=14, description="按天的行程块")
    budget_estimate: float | None = Field(default=None, ge=0)
    summary: str | None = Field(default=None, max_length=2000, description="方案一句话摘要")


class EvidenceItem(BaseModel):
    """一条工具证据：哪个工具、关键结论是什么（存摘要，不存原始大 JSON）。"""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(max_length=80)
    summary: str = Field(max_length=300)


def _norm(text: str) -> str:
    """比较用的归一化：折叠空白、忽略大小写。"""
    return " ".join(text.split()).casefold()


class SessionData(BaseModel):
    """data.json：本轮对话的结构化事实。"""

    model_config = ConfigDict(extra="forbid")

    version: int = 3
    requirements: Requirements = Field(default_factory=Requirements)
    plan: PlanDraft = Field(default_factory=PlanDraft)
    evidence: list[EvidenceItem] = Field(default_factory=list, max_length=40)
    pending_questions: list[str] = Field(default_factory=list, max_length=5)
    asked_questions: list[str] = Field(default_factory=list, max_length=10)
    user_notes: list[str] = Field(default_factory=list, max_length=20)
    updated_at: str | None = None

    def add_user_note(self, text: str) -> bool:
        """追加用户原话；同一句话只记一次。返回是否真的写入。

        这是事实集合，不是聊天记录——重复内容由 audit.jsonl 保留。
        """
        note = text.strip()[:300]
        if not note:
            return False
        if any(_norm(existing) == _norm(note) for existing in self.user_notes):
            return False
        if len(self.user_notes) >= 20:
            self.user_notes.pop(0)  # 满额丢最旧，避免加载时触发 max_length 校验失败
        self.user_notes.append(note)
        return True

    def add_evidence(self, tool: str, summary: str) -> bool:
        """追加工具证据；tool + 摘要相同视为重复。返回是否真的写入。"""
        item = EvidenceItem(tool=tool, summary=summary.strip()[:300])
        if not item.summary:
            return False
        for existing in self.evidence:
            if existing.tool == item.tool and _norm(existing.summary) == _norm(item.summary):
                return False
        if len(self.evidence) >= 40:
            self.evidence.pop(0)
        self.evidence.append(item)
        return True


class SessionMeta(BaseModel):
    """meta.json：会话元信息。"""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    tenant_id: str = ""
    chat_id: str = ""
    user_id: str = ""
    turn: int = Field(default=0, ge=0)
    schema_version: int = 1
    doc_token: str | None = None
    doc_url: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class WorkspaceUpdate(BaseModel):
    """`workspace.write` 动作的入参：对 data.json 的一个部分更新。

    - `set_*` 字段整体替换对应块（requirements 深合并由 workspace 做）；
    - `evidence_add` / `note_add` 追加而不是替换；
    - `pending_questions` / `asked_questions` 整体替换（模型给出新清单）。
    """

    model_config = ConfigDict(extra="forbid")

    requirements: dict[str, Any] | None = None
    plan: PlanDraft | None = None
    evidence_add: EvidenceItem | None = None
    note_add: str | None = Field(default=None, max_length=300)
    pending_questions: list[str] | None = Field(default=None, max_length=5)
    asked_questions: list[str] | None = Field(default=None, max_length=10)
