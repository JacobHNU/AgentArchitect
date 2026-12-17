"""契约层：notebook 12 第 1–2 章用到的全部数据结构。

- ``RequirementBrief``：步骤 1 的需求描述——业务背景 / 目标用户 / 现有流程 /
  目标结果四块（§2.1），只带事实，不提前规定输出结构；
- ``ProductSection`` / ``ProductPlan``：步骤 4 的结构化产品计划（§2.2），
  8 个 key 与第 0 章产品设计文档的 8 个部分一一对应、顺序固定；
- ``ActionItem``：步骤 6 的行动项七字段（§2.4）；
- ``ItemOutput``：单个行动项的模型输出契约，只允许覆盖该行动项声明的部分；
- ``ItemState`` / ``PipelineRunResult``：步骤 7 循环的运行时状态（§2.5）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# §2.2：八个 key 固定、顺序固定——可校验、可比较、可组合的基础
SectionKey = Literal[
    "background", "users", "value", "scenarios",
    "features", "interaction", "implementation", "risks",
]

SECTION_KEYS: tuple[SectionKey, ...] = (
    "background", "users", "value", "scenarios",
    "features", "interaction", "implementation", "risks",
)

SECTION_TITLES: dict[str, str] = {
    "background": "产品背景",
    "users": "目标用户",
    "value": "商业价值",
    "scenarios": "关键场景",
    "features": "功能方案",
    "interaction": "交互方案",
    "implementation": "实现方案",
    "risks": "风险与验证",
}

MIN_CONTENT = 80    # §1.2：每部分最低交付契约——少于 80 字视为没有写开
MAX_CONTENT = 1200
MAX_SUMMARY = 200


class RequirementBrief(BaseModel):
    """步骤 1：需求、场景描述。

    四块各自回答一个问题（§2.1）：业务背景回答"为什么现在要做"，
    目标用户回答"谁在什么位置"，现有流程回答"今天怎么做的"，
    目标结果回答"希望变成什么样"。最常见的错误是把输出结构混进来，
    让模型急着填表而不是先理解问题——所以这里只有内容字段。
    """

    title: str
    background: str
    users: str
    process: str
    goal: str

    def to_text(self) -> str:
        return (
            f"【产品名称】{self.title}\n"
            f"【业务背景】{self.background}\n"
            f"【目标用户】{self.users}\n"
            f"【现有流程】{self.process}\n"
            f"【目标结果】{self.goal}"
        )


class SectionDraft(BaseModel):
    """模型返回的单个部分草稿。

    key 先按 ``str`` 收——模型可能返回大小写或别名字面量；宽松输入在
    应用侧收敛，宽松契约在组装时再变严（模型与工程分工：输出引导宽松，
    程序校验严格）。
    """

    key: str
    summary: str = Field(default="", max_length=MAX_SUMMARY)
    content: str = Field(min_length=MIN_CONTENT, max_length=MAX_CONTENT)


class ProductSection(BaseModel):
    """结构化产品计划的一个部分：key 必须是 8 个固定值之一。"""

    key: SectionKey
    title: str
    summary: str = Field(default="", max_length=MAX_SUMMARY)
    content: str = Field(min_length=MIN_CONTENT, max_length=MAX_CONTENT)


class ProductPlan(BaseModel):
    """有结构的产品计划：恰好 8 个部分，且按 SECTION_KEYS 顺序完整覆盖。"""

    title: str
    sections: list[ProductSection] = Field(min_length=8, max_length=8)

    @field_validator("sections")
    @classmethod
    def _keys_complete_and_ordered(cls, value: list[ProductSection]) -> list[ProductSection]:
        keys = tuple(s.key for s in value)
        if keys != SECTION_KEYS:
            raise ValueError(
                f"sections 必须按固定顺序完整覆盖 8 个部分，"
                f"期望 {SECTION_KEYS}，实际 {keys}"
            )
        return value


class ActionItem(BaseModel):
    """步骤 6：拆解出的具体行动项（§2.4 的七个字段）。

    行动项的质量决定后面生成与组装的质量：字段缺失的行动项，
    最后一定会在组装时暴露。
    """

    id: str
    goal: str
    sections: list[SectionKey]
    depends_on: list[str] = Field(default_factory=list)
    input_spec: list[str]
    output_spec: dict[str, str]  # section key -> 这一部分的产出要求
    acceptance: list[str]


class ItemOutput(BaseModel):
    """单个行动项的模型输出契约：只允许覆盖该行动项声明的 sections。"""

    sections: list[SectionDraft] = Field(min_length=1, max_length=8)

    def collect(self, item: ActionItem) -> dict[str, SectionDraft]:
        """按行动项声明收敛输出：多了报错、少了报错、重复报错。"""
        allowed = set(item.sections)
        found: dict[str, SectionDraft] = {}
        for draft in self.sections:
            if draft.key not in allowed:
                raise ValueError(f"任务 {item.id} 返回了声明之外的部分: {draft.key!r}")
            if draft.key in found:
                raise ValueError(f"任务 {item.id} 重复返回部分: {draft.key!r}")
            found[draft.key] = draft
        missing = allowed - set(found)
        if missing:
            raise ValueError(f"任务 {item.id} 缺少部分: {sorted(missing)}")
        return found


ROUTE_MODES = ("business", "scenario", "technical", "full")


class RouteDecision(BaseModel):
    """§3.3 的路由结果契约：mode / confidence / reason 三字段。

    Routing 只决定"这次讨论偏哪"（§3.4：视角，不是路线图）；
    工程侧用 ``MODE_EMPHASIS``（routing.py）把它映射成篇幅侧重，
    经 ``run_pipeline(decision=...)`` 注入每个行动项的生成上下文。
    """

    mode: Literal["business", "scenario", "technical", "full"]
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=200)


class PlanDocument(BaseModel):
    """§4.2：Plan 文书——生成产品方案**之前**的协作契约（不是方案的一部分）。

    两个标准：足够具体（用户能指出"这部分不要""顺序换一下"）、
    不越界（只描述怎么推进，不提前写方案内容）。工程校验三道：
    sections 是 8 个 key 的非空子集且无重复；order 必须是 sections 的
    置换（同一集合）；questions 最多 2 个（与 instruct 同款约束）。
    """

    goal: str = Field(min_length=1)
    mode: Literal["business", "scenario", "technical", "full"]
    sections: list[SectionKey] = Field(min_length=1, max_length=8)
    order: list[SectionKey]
    questions: list[str] = Field(default_factory=list, max_length=2)
    deliverable: str = Field(min_length=1)
    acceptance: list[str] = Field(min_length=1)

    @field_validator("sections")
    @classmethod
    def _sections_unique(cls, value: list[SectionKey]) -> list[SectionKey]:
        if len(set(value)) != len(value):
            raise ValueError(f"sections 有重复: {value}")
        return value

    @model_validator(mode="after")
    def _order_is_permutation(self) -> "PlanDocument":
        if sorted(self.order) != sorted(self.sections):
            raise ValueError(
                f"order 必须是 sections 的置换（同一集合）；"
                f"sections={self.sections}，order={self.order}"
            )
        return self


class DeliveryDocument(BaseModel):
    """Plan 模式的部分交付（§4.1 的文书形态 + §2.7 缺口可见原则）。

    只包含 Plan 覆盖的部分（按 plan.order 排列）；暂不展开与待确认
    显式列出——缺口可见，不伪装完成。
    """

    title: str
    sections: list[ProductSection] = Field(min_length=1)
    pending: list[SectionKey] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    deliverable: str = ""


ItemStatus = Literal["pending", "running", "done", "blocked"]


@dataclass
class ItemState:
    """步骤 7 的单任务状态：§2.5 要求的状态记录（pending/running/done/blocked）。"""

    id: str
    status: ItemStatus = "pending"
    attempts: int = 0
    error: str = ""
    duration_ms: int = 0


@dataclass
class PipelineRunResult:
    """一次拆解生成的全部产物：按 key 存放的结果 + 状态 + 组装后的计划与文档。"""

    title: str
    results: dict[str, str] = field(default_factory=dict)    # key -> 正文（步骤 7 落盘）
    summaries: dict[str, str] = field(default_factory=dict)  # key -> 概要（上游只传摘要）
    states: dict[str, ItemState] = field(default_factory=dict)
    plan: ProductPlan | None = None                          # 步骤 8 组装产物（完整八部分）
    delivery: "DeliveryDocument | None" = None               # Plan 模式的部分交付
    document: str = ""                                       # 步骤 9 最终 markdown
    decision: RouteDecision | None = None                    # §3.3 本次路由决策（交付留痕）
    plan_document: "PlanDocument | None" = None              # §4.2 本轮 Plan 文书（交付留痕）
    duration_ms: int = 0

    @property
    def blocked(self) -> list[str]:
        return [i for i, s in self.states.items() if s.status == "blocked"]

    @property
    def done(self) -> list[str]:
        return [i for i, s in self.states.items() if s.status == "done"]
