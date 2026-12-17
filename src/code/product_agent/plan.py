"""第 4 章 Plan：先停在计划——生成方案之前的协作契约。

- ``make_plan``：§4.3——Plan 的输入是案例 + 用户这句话 + Routing 结果，
  一次结构化请求产出 ``PlanDocument``；
- ``derive_items``：把 Plan 编译成行动项子集（§4.4 的"改计划便宜"——
  修改发生在文书上，执行按编译结果走）。

工程裁决的两件事：

1. **Plan 不得改变路由视角**：``plan.mode`` 必须等于 ``RouteDecision.mode``
   ——用户想换视角应该重新 Routing，而不是让 Plan 偷偷换；
2. **执行粒度**：项间顺序仍受依赖约束（拓扑序）；``plan.order`` 决定
   项内 key 顺序与最终组装顺序。
"""

from __future__ import annotations

from .contracts import ActionItem, PlanDocument, RequirementBrief, RouteDecision
from .decompose import topological_order
from .model import ModelOutputError, SectionGenerator


def build_plan_payload(
    brief_text: str,
    user_text: str,
    decision: RouteDecision,
) -> str:
    """§4.3：Plan 的三样输入——案例、用户这句话、路由结果。"""
    return "\n".join([
        "【需求描述】",
        brief_text,
        "",
        "【用户输入】",
        user_text.strip(),
        "",
        "【路由结果】",
        f"- mode: {decision.mode}（confidence {decision.confidence:.2f}；{decision.reason[:80]}）",
    ])


def make_plan(
    brief: RequirementBrief,
    *,
    user_text: str,
    decision: RouteDecision,
    generator: SectionGenerator | None = None,
    max_attempts: int = 2,
) -> PlanDocument:
    """生成 Plan 文书：模型一次结构化请求 + 工程两道裁决。

    - 契约校验（子集/置换/上限）失败 → 重试（requester 路径下抛出）；
    - ``plan.mode != decision.mode`` → 视为改变了路由视角，拒绝并重试。
    """
    router = generator or SectionGenerator()
    payload = build_plan_payload(brief.to_text(), user_text, decision)
    last_error: Exception | None = None
    for _ in range(max_attempts):
        try:
            plan = router.request_plan_document(payload)
        except ModelOutputError as exc:
            last_error = exc
            continue
        if plan.mode != decision.mode:
            last_error = ModelOutputError(
                f"Plan 改变了路由视角：路由 {decision.mode}，计划 {plan.mode}"
                "——换视角请重新 Routing，而不是改 Plan"
            )
            continue
        return plan
    raise last_error if last_error is not None else ModelOutputError("Plan 生成失败")


def derive_items(items: list[ActionItem], plan: PlanDocument) -> list[ActionItem]:
    """把 Plan 编译成行动项子集（§4.4：改 Plan.sections 只影响调度）。

    - 只保留覆盖了 plan.sections 的行动项；项内 key 按 ``plan.order`` 排；
    - ``output_spec`` 同步裁剪到幸存 key；
    - ``depends_on`` 重映射到幸存任务（T3 被裁掉时，T4 的依赖改为 T1/T2）；
    - 项间执行顺序仍走拓扑序——依赖显式化优先于 plan.order。
    """
    covered = set(plan.sections)
    derived_ids: list[str] = []
    derived: list[ActionItem] = []
    for item in topological_order(items):
        keys = sorted(
            (s for s in item.sections if s in covered),
            key=plan.order.index,
        )
        if not keys:
            continue
        deps = [d for d in item.depends_on if d in derived_ids]
        derived.append(item.model_copy(update={
            "sections": keys,
            "depends_on": deps,
            "output_spec": {k: item.output_spec[k] for k in keys},
        }))
        derived_ids.append(item.id)
    if not derived:
        raise ValueError(f"Plan 未覆盖任何可拆解的部分: {plan.sections}")
    return derived
