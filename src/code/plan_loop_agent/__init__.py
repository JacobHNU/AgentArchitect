"""plan_loop_agent：第 13 课——先问清，再计划，再按状态板推进。

三阶段回路（notebook 13 §5.1）：

    1 Plan 模式   需求+信息框架 → ask_user 补缺口（每轮 ≤3）→ 自然语言计划书
    2 Plan→任务   第二次请求拆任务（deliverable/done_when/slot/依赖）→ 程序建状态板
    3 状态板 Loop  每轮选一项任务 → 生成 → 对照 done_when 验收 → 写回槽位
    4 交付        程序按所选文档模板组装，默认产品设计文档

一句话：模型做判断，程序持状态；只拆文档任务，不执行外部动作。
模型请求统一走 Agently（`Agently.create_agent()` 链 + output spec + pydantic 校验），
编排由本模块的同步循环实现（12 课 flow.py 已示范 TriggerFlow 引擎）。
"""

from .contracts import (
    AcceptanceItem,
    AnswerSource,
    AskUserItem,
    CriterionReview,
    LoopConfig,
    LoopReport,
    PendingGap,
    PlanContext,
    PlanDraft,
    PlanEditOp,
    PlanRoundOutput,
    PlanStage,
    Requirement,
    RequirementMeasure,
    RequirementOp,
    ReviewVerdict,
    RoundLog,
    StageOp,
    Suggestion,
    Task,
    TaskBoard,
    TaskReviewResult,
)
from .plan_mode import PlanModeSession, render_plan_document
from .task_board import split_tasks
from .loop import TaskBoardLoop
from .pipeline import run_plan_loop
from .templates import DocumentTemplate, SectionSpec, TEMPLATES

__all__ = [
    "AcceptanceItem",
    "AnswerSource",
    "AskUserItem",
    "CriterionReview",
    "DocumentTemplate",
    "LoopConfig",
    "LoopReport",
    "PendingGap",
    "PlanDraft",
    "PlanContext",
    "PlanEditOp",
    "PlanModeSession",
    "PlanRoundOutput",
    "PlanStage",
    "Requirement",
    "RequirementMeasure",
    "RequirementOp",
    "ReviewVerdict",
    "RoundLog",
    "SectionSpec",
    "StageOp",
    "Suggestion",
    "Task",
    "TaskBoard",
    "TaskBoardLoop",
    "TaskReviewResult",
    "TEMPLATES",
    "render_plan_document",
    "run_plan_loop",
    "split_tasks",
]
