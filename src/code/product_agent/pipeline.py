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

from .assemble import assemble, to_markdown
from .contracts import PipelineRunResult, RequirementBrief, RouteDecision
from .decompose import default_decomposition, item_for_section
from .generate import run_items
from .model import SectionGenerator
from .routing import emphasis_block

_UNSET = object()  # 区分"未传 decision"与"显式传 None"


def run_pipeline(
    brief: RequirementBrief,
    *,
    title: str,
    generator: SectionGenerator | None = None,
    items: list | None = None,
    decision: RouteDecision | None = None,
) -> PipelineRunResult:
    """步骤 1–9 全链路：需求 →（路由）→ 拆解 → 循环生成 → 组装 → 最终文档。

    ``decision``：§3.3 的路由决策（``recognize_intent`` 的产物）。
    只影响每个行动项 payload 里的【本次侧重】说明——注意力和篇幅
    放在哪里（§3.1）；不改拆解结构、顺序与验收（§3.4：Routing 决定
    视角，不决定过程）。决策留存在 ``result.decision`` 供交付复盘。

    有行动项 blocked 时不组装（``plan``/``document`` 留空），状态
    原样返回——缺口可见，不伪装完成（§2.7 交付原则）。
    """
    generator = generator or SectionGenerator()
    items = items if items is not None else default_decomposition()
    title = title or brief.title
    emphasis = emphasis_block(decision) if decision is not None else None

    t0 = time.perf_counter()
    result = run_items(brief, items, generator, title=title, emphasis=emphasis)
    if not result.blocked:
        result.plan = assemble(result.results, result.summaries, title=title)
        result.document = to_markdown(result.plan)
    result.decision = decision
    result.duration_ms = int((time.perf_counter() - t0) * 1000)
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
) -> PipelineRunResult:
    """§2.7 回流路径：用户指出某一部分要改 → 定位行动项 → 只重跑它 → 重新组装。

    用户说"只改功能方案"时：定位到 T3 → 只重跑 T3（T1/T2/T4 沿用）→
    重新组装 → 再交付。这是拆解带来的直接收益：修改成本与重生成整篇无关。

    ``decision``：默认（``_UNSET``）自动沿用上一轮的 ``previous.decision``，
    保证重跑与原生成在同一侧重口径下；传入新 ``RouteDecision`` 可换视角，
    传 ``None`` 显式清除侧重。
    """
    items = items if items is not None else default_decomposition()
    item_for_section(items, key)  # 定位到对应行动项；key 无归属时直接报错
    generator = generator or SectionGenerator()
    title = title or previous.title
    if decision is _UNSET:
        decision = previous.decision
    emphasis = emphasis_block(decision) if decision is not None else None

    t0 = time.perf_counter()
    result = run_items(brief, items, generator, title=title, previous=previous,
                       only={key}, emphasis=emphasis)
    if not result.blocked:
        result.plan = assemble(result.results, result.summaries, title=title)
        result.document = to_markdown(result.plan)
    result.decision = decision
    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    return result
