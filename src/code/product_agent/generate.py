"""步骤 3–4 与步骤 7：一次生成基线 + 行动项循环。

- ``generate_once``：第 1 章的基线——一次请求生成完整产品计划，
  用于与拆解生成按同一把尺子对比（结构完整 ≠ 逐段深入）；
- ``run_items``：§2.5 的行动项循环。这是**计划驱动**的循环，不是
  ReAct Loop：循环边界由预先定义的行动项与依赖决定，模型不做工具
  选择，停止条件是"所有行动项完成或失败"，失败处理是单任务重试
  或标记 blocked，而不是回填 observation 让模型换策略。

循环的四条执行规则（§2.5）：

1. 顺序：按拓扑序（``decompose.topological_order``）；
2. 单任务重试：``previous`` 中 done 的行动项直接沿用，只跑缺的部分；
3. 失败隔离：一个行动项重试耗尽 → blocked；依赖它的行动项不请求、
   直接 blocked（上游未完成）——T2 失败不影响 T1；
4. 上游只传摘要：传依赖部分的概要，不传全文（上下文长度控制）。
"""

from __future__ import annotations

import time

from .contracts import (
    ActionItem,
    ItemState,
    PipelineRunResult,
    ProductPlan,
    RequirementBrief,
)
from .decompose import topological_order
from .model import ModelOutputError, ModelRequestError, SectionGenerator


def generate_once(
    brief: RequirementBrief,
    *,
    title: str,
    generator: SectionGenerator | None = None,
) -> ProductPlan:
    """§1.3：把案例和八个部分的要求一次性写进 Prompt，让模型返回一个 ProductPlan。"""
    generator = generator or SectionGenerator()
    return generator.request_plan(brief.to_text(), title)


class RunOptions:
    """单个行动项的应用级重试预算（请求级重试在 SectionGenerator 内已有一轮）。"""

    def __init__(self, max_item_retries: int = 2) -> None:
        self.max_item_retries = max_item_retries


def run_items(
    brief: RequirementBrief,
    items: list[ActionItem],
    generator: SectionGenerator,
    *,
    title: str,
    previous: PipelineRunResult | None = None,
    only: set[str] | None = None,
    emphasis: str | None = None,
    options: RunOptions | None = None,
) -> PipelineRunResult:
    """按拓扑序逐项请求、校验、保存（步骤 7）。

    ``previous``：上一轮结果——done 的行动项直接沿用（单任务重试）；
    ``only``：只重跑覆盖这些 section 的行动项（§2.7 回流路径），其
    旧结果先移除，避免新旧混存；
    ``emphasis``：Routing 侧重说明（§3.1），逐行动项透传给请求层。
    """
    options = options or RunOptions()
    ordered = topological_order(items)
    case_text = brief.to_text()
    result = PipelineRunResult(title=title)

    rerun_ids: set[str] = set()
    if only:
        rerun_ids = {it.id for it in ordered if set(it.sections) & only}

    prev_states = previous.states if previous else {}
    for item in ordered:
        old = prev_states.get(item.id)
        if old is not None and old.status == "done" and item.id not in rerun_ids:
            result.states[item.id] = ItemState(
                id=item.id, status="done",
                attempts=old.attempts, duration_ms=old.duration_ms,
            )
        else:
            result.states[item.id] = ItemState(id=item.id)

    # 沿用上一轮的局部结果；被重跑的行动项先清掉旧产物
    if previous is not None:
        result.results = dict(previous.results)
        result.summaries = dict(previous.summaries)
    for item in ordered:
        if item.id in rerun_ids:
            for key in item.sections:
                result.results.pop(key, None)
                result.summaries.pop(key, None)

    t0 = time.perf_counter()
    for item in ordered:
        state = result.states[item.id]
        if state.status == "done":
            continue

        # 失败隔离的另一半：上游 blocked 的行动项不再请求
        pending_deps = [
            dep for dep in item.depends_on
            if result.states.get(dep) is None or result.states[dep].status != "done"
        ]
        if pending_deps:
            state.status = "blocked"
            state.error = "上游未完成: " + ",".join(pending_deps)
            continue

        # 上游只传摘要：依赖任务的各部分概要，不传全文（§2.4 长度问题之一）
        upstream: dict[str, str] = {}
        for dep in item.depends_on:
            for key in ordered_by_id(ordered)[dep].sections:
                if key in result.summaries:
                    upstream[key] = result.summaries[key]

        state.status = "running"
        item_t0 = time.perf_counter()
        parts: dict[str, object] | None = None
        for attempt in range(1, options.max_item_retries + 1):
            state.attempts = attempt
            try:
                parts = generator.request_sections(item, case_text, upstream, emphasis=emphasis)
                break
            except (ModelOutputError, ModelRequestError) as exc:
                state.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        state.duration_ms = int((time.perf_counter() - item_t0) * 1000)

        if parts is None:
            state.status = "blocked"  # 重试耗尽——记录状态，循环继续（失败隔离）
            continue
        state.status = "done"
        state.error = ""
        for key, draft in parts.items():  # type: ignore[union-attr]
            result.results[key] = draft.content.strip()
            result.summaries[key] = draft.summary.strip()

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    return result


def ordered_by_id(ordered: list[ActionItem]) -> dict[str, ActionItem]:
    return {item.id: item for item in ordered}
