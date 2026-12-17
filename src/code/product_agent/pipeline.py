"""第 2 章九步链路的编排：``run_pipeline`` 与 ``rerun_section``。

九步执行链路（notebook 12 §2.0）：

    需求描述(1) → 模型请求(2) → 产品计划(3) → 有结构的产品计划(4)
      → 先定行动拆解(5) → 拆解的行动项(6) → 根据行动项循环生成(7)
      → 组装(8) → 给用户最终结果(9)

其中 5 / 6 / 8 / 9 由程序裁决（拆解表、行动项契约、拼接校验、文档渲染），
2 / 3 / 4 / 7 由模型生成——这就是模型与工程的分工（§2.6 的对照表）。
"""

from __future__ import annotations

import time

from .assemble import assemble, assemble_delivery, to_markdown
from .contracts import PlanDocument, PipelineRunResult, RequirementBrief, RouteDecision
from .decompose import default_decomposition, item_for_section
from .generate import run_items
from .model import SectionGenerator
from .plan import derive_items
from .routing import emphasis_block

_UNSET = object()  # 区分"未传 decision"与"显式传 None"

# 执行引擎：flow = TriggerFlow 工作流（Agently 编排组件，默认）；
# loop = 顺序循环（generate.run_items，参考实现，笔记本 §2.5 走读）
ENGINES = ("flow", "loop")


def _run_engine(brief, items, generator, *, title, emphasis, engine,
                previous=None, only=None, options=None):
    if engine == "flow":
        import asyncio

        from .flow import run_items_flow

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(  # CLI / pytest：无运行中的事件循环
                run_items_flow(brief, items, generator, title=title,
                               emphasis=emphasis, previous=previous,
                               only=only, options=options)
            )
        raise RuntimeError(
            "当前已在异步环境中（如 Jupyter 内核）：请改用 await run_pipeline_async(...)"
        )
    return run_items(brief, items, generator, title=title, emphasis=emphasis,
                     previous=previous, only=only, options=options)


def run_pipeline(
    brief: RequirementBrief,
    *,
    title: str,
    generator: SectionGenerator | None = None,
    items: list | None = None,
    decision: RouteDecision | None = None,
    plan: PlanDocument | None = None,
    engine: str = "flow",
) -> PipelineRunResult:
    """步骤 1–9 全链路：需求 →（路由）→（Plan）→ 拆解 → 循环生成 → 组装 → 交付。

    ``decision``：§3.3 的路由决策——只影响【本次侧重】（§3.1）；
    ``plan``：§4.2 的 Plan 文书——决定覆盖哪些部分与组装顺序，
    只生成覆盖部分，其余进 ``pending``（暂不展开），交付为
    ``DeliveryDocument``（缺口可见，不伪装完成）；
    ``engine``：``"flow"``（默认，Agently TriggerFlow 工作流）或
    ``"loop"``（顺序循环参考实现）——同一契约双后端（04 课范式）。

    有行动项 blocked 时不组装（``plan``/``delivery``/``document`` 留空），
    状态原样返回。
    """
    if engine not in ENGINES:
        raise ValueError(f"engine 必须是 {ENGINES} 之一，收到: {engine!r}")
    generator = generator or SectionGenerator()
    base_items = items if items is not None else default_decomposition()
    exec_items = derive_items(base_items, plan) if plan is not None else base_items
    title = title or brief.title
    emphasis = emphasis_block(decision) if decision is not None else None

    t0 = time.perf_counter()
    result = _run_engine(brief, exec_items, generator, title=title,
                         emphasis=emphasis, engine=engine)
    _finalize(result, plan=plan, decision=decision, title=title, t0=t0)
    return result


def _finalize(result: PipelineRunResult, *, plan, decision, title, t0) -> None:
    """组装/留痕收口：Plan 模式走部分交付，其余走完整八部分。"""
    if not result.blocked:
        if plan is None:
            result.plan = assemble(result.results, result.summaries, title=title)
            result.document = to_markdown(result.plan)
        else:
            delivery = assemble_delivery(result.results, result.summaries, plan, title=title)
            result.delivery = delivery
            result.document = to_markdown(delivery)
    result.decision = decision
    result.plan_document = plan
    result.duration_ms = int((time.perf_counter() - t0) * 1000)


async def run_pipeline_async(
    brief: RequirementBrief,
    *,
    title: str,
    generator: SectionGenerator | None = None,
    items: list | None = None,
    decision: RouteDecision | None = None,
    plan: PlanDocument | None = None,
    engine: str = "flow",
) -> PipelineRunResult:
    """``run_pipeline`` 的异步版：Jupyter 内核里 ``await`` 调用。

    flow 引擎走 TriggerFlow 原生异步；loop 引擎经 ``asyncio.to_thread``
    保留同步语义。组装与留痕逻辑与同步版完全一致。
    """
    if engine not in ENGINES:
        raise ValueError(f"engine 必须是 {ENGINES} 之一，收到: {engine!r}")
    generator = generator or SectionGenerator()
    base_items = items if items is not None else default_decomposition()
    exec_items = derive_items(base_items, plan) if plan is not None else base_items
    title = title or brief.title
    emphasis = emphasis_block(decision) if decision is not None else None

    t0 = time.perf_counter()
    if engine == "flow":
        from .flow import run_items_flow

        result = await run_items_flow(brief, exec_items, generator, title=title,
                                      emphasis=emphasis)
    else:
        import asyncio

        result = await asyncio.to_thread(
            run_items, brief, exec_items, generator, title=title, emphasis=emphasis
        )
    _finalize(result, plan=plan, decision=decision, title=title, t0=t0)
    return result


def rerun_section(
    previous: PipelineRunResult,
    brief: RequirementBrief,
    *,
    key: str,
    generator: SectionGenerator | None = None,
    items: list | None = None,
    title: str = "",
    decision: RouteDecision | None | object = _UNSET,
    engine: str = "flow",
) -> PipelineRunResult:
    """§2.7 回流路径：用户指出某一部分要改 → 定位行动项 → 只重跑它 → 重新组装。

    用户说"只改功能方案"时：定位到 T3 → 只重跑 T3（T1/T2/T4 沿用）→
    重新组装 → 再交付。这是拆解带来的直接收益：修改成本与重生成整篇无关。

    ``decision``：默认（``_UNSET``）自动沿用上一轮的 ``previous.decision``，
    保证重跑与原生成在同一侧重口径下；传入新 ``RouteDecision`` 可换视角，
    传 ``None`` 显式清除侧重。

    Plan 模式（上一轮带 Plan 文书）下：``key`` 必须在 Plan 覆盖范围内，
    否则直接报错；重组装仍走部分交付（``DeliveryDocument``），Plan 与
    侧重一并沿用。
    """
    base_items = items if items is not None else default_decomposition()
    item_for_section(base_items, key)  # 定位到对应行动项；key 无归属时直接报错
    plan_doc = previous.plan_document
    if plan_doc is not None and key not in plan_doc.sections:
        raise ValueError(
            f"部分 {key} 不在本轮 Plan 覆盖范围内（覆盖: {plan_doc.sections}）"
            "——要补这一部分，先改 Plan 再重跑"
        )
    # Plan 模式下在被裁剪的派生行动项上重跑——被 Plan 裁掉的任务不发请求
    exec_items = derive_items(base_items, plan_doc) if plan_doc is not None else base_items
    generator = generator or SectionGenerator()
    title = title or previous.title
    if decision is _UNSET:
        decision = previous.decision
    emphasis = emphasis_block(decision) if decision is not None else None

    t0 = time.perf_counter()
    result = _run_engine(brief, exec_items, generator, title=title,
                         emphasis=emphasis, engine=engine,
                         previous=previous, only={key})
    if not result.blocked:
        if plan_doc is not None:
            delivery = assemble_delivery(result.results, result.summaries, plan_doc,
                                         title=title)
            result.delivery = delivery
            result.document = to_markdown(delivery)
        else:
            result.plan = assemble(result.results, result.summaries, title=title)
            result.document = to_markdown(result.plan)
    result.decision = decision
    result.plan_document = plan_doc
    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    return result
