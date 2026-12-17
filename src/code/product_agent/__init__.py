"""第 12 课：模型驱动的任务拆解——从用户需求到产品设计文档。

对应 notebook 12 第 1–2 章（第 3 章 Routing 之前）：

- §1.3 一次生成基线：``generate_once``；
- §2.0 九步执行链路：``run_pipeline``（需求 → 请求 → 计划 → 结构化 → 拆解
  → 行动项 → 循环生成 → 组装 → 最终文档）；
- §2.7 局部重跑回流：``rerun_section``。

模型与工程的分工（§2.3–2.6）：模型只做"写某一部分"的局部生成；
拆解、依赖顺序、组装、验收全部由程序裁决。
"""

from .contracts import (
    ActionItem,
    DeliveryDocument,
    ItemOutput,
    ItemState,
    ItemStatus,
    PlanDocument,
    PipelineRunResult,
    ProductPlan,
    ProductSection,
    RequirementBrief,
    SECTION_KEYS,
    SECTION_TITLES,
    SectionDraft,
    SectionKey,
)
from .case import DEFAULT_TITLE, MEETING_ASSISTANT_BRIEF
from .decompose import default_decomposition, item_for_section, topological_order
from .generate import generate_once, run_items
from .pipeline import rerun_section, run_pipeline, run_pipeline_async
from .plan import derive_items, make_plan
from .routing import ROUTE_MODES, IntentGenerator, RouteDecision, recognize_intent

__all__ = [
    "ActionItem",
    "DEFAULT_TITLE",
    "DeliveryDocument",
    "IntentGenerator",
    "ItemOutput",
    "ItemState",
    "ItemStatus",
    "MEETING_ASSISTANT_BRIEF",
    "PlanDocument",
    "PipelineRunResult",
    "ROUTE_MODES",
    "RouteDecision",
    "ProductPlan",
    "ProductSection",
    "RequirementBrief",
    "SECTION_KEYS",
    "SECTION_TITLES",
    "SectionDraft",
    "SectionKey",
    "default_decomposition",
    "derive_items",
    "generate_once",
    "make_plan",
    "item_for_section",
    "recognize_intent",
    "rerun_section",
    "run_items",
    "run_pipeline",
    "run_pipeline_async",
    "topological_order",
]
