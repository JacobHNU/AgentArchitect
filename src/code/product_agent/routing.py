"""第 3 章 Routing：意图识别——根据用户输入选择产品讨论模式。

§3.3 的分工原则：**模型负责"听懂"，程序负责"允许什么、怎么兜底、
留下什么记录"**。

| 环节 | 模型 | 工程（本模块） |
| --- | --- | --- |
| 理解输入 | 判断关注商业、场景还是技术 | 提供可选模式清单与定义（instruct） |
| 输出结果 | 返回 mode/confidence/reason | schema 校验，拒绝非法模式 |
| 兜底 | 给出理由 | 置信度低于阈值切 `full` |
| 可干预 | — | 用户显式指定模式，优先级最高 |
| 可观测 | — | 每次请求与结果都留在 `generator.calls` |

对齐 Agently 技能的请求契约：runtime 事实放 input、行为规则放
instruct、下游消费的确切形状放 output；所有可满足的校验规则在第一次
请求前就写进 instruct；mode 的合法值成员由 host 复核。
"""

from __future__ import annotations

from typing import Any, Callable

from pydantic import ValidationError

from .contracts import ROUTE_MODES, RouteDecision, SectionKey
from .model import ModelOutputError, SectionGenerator

__all__ = [
    "MODE_EMPHASIS",
    "ROUTE_MODES",
    "IntentGenerator",
    "RouteDecision",
    "emphasis_block",
    "emphasis_for",
    "recognize_intent",
]


ROUTE_SPEC: dict[str, tuple[Any, str, bool]] = {
    "mode": (str, "business/scenario/technical/full 四个值之一", True),
    "confidence": (float, "0 到 1 之间的判断置信度", True),
    "reason": (str, "一句话判断理由，不超过 200 字", True),
}

ROUTE_SYSTEM = "你是产品方案讨论助手的路由器，只输出结构化结果。"

ROUTE_INSTRUCT = """根据用户输入判断本次产品讨论的侧重点，从四个模式中选一个：
- business：关注商业论证——值不值得做、预算与投入产出、给老板看的理由；
- scenario：关注使用流程——用户具体怎么用、体验细节与异常处理；
- technical：关注实现可行性——集成与依赖、架构、能不能接；
- full：还没有明确侧重点，或信号不足。

判断信号有四类：显式关注点（"先看技术可行性"）、用户角色（"我是研发负责人"）、
提供的材料（架构图/访谈记录/财务报表）、问题类型（"能不能接飞书？"）。
不确定性规则：信号不足时选 full，不要硬猜；多个信号冲突时，
取用户最近一次明确表达的关注点。
只输出 JSON 对象，字段为 mode（四个值之一）、confidence（0–1）、
reason（不超过 200 字）。"""


class IntentGenerator(SectionGenerator):
    """路由请求器：复用 SectionGenerator 的发送设施与请求记录。"""

    def request_decision(self, user_text: str, case_text: str = "") -> RouteDecision:
        blocks = []
        if case_text.strip():
            blocks += ["【产品背景】", case_text.strip(), ""]
        blocks += ["【用户输入】", user_text.strip()]
        payload = "\n".join(blocks)

        def guard(data: Any, context: Any = None) -> dict[str, Any]:
            try:
                RouteDecision.model_validate(data)
            except ValidationError as exc:
                return {"ok": False, "reason": str(exc)[:400]}
            return {"ok": True}

        data = self._send(
            kind="route",
            payload=payload,
            instruct=ROUTE_INSTRUCT,
            system=ROUTE_SYSTEM,
            spec=ROUTE_SPEC,
            ensure=["mode", "confidence", "reason"],
            guard=guard,
        )
        try:
            return RouteDecision.model_validate(data)
        except ValidationError as exc:
            raise ModelOutputError(f"路由结果未通过契约校验: {str(exc)[:400]}") from exc


# §3.1：模式 → 应占更大篇幅的部分（"这次讨论把注意力和篇幅放在哪里"）
MODE_EMPHASIS: dict[str, tuple[SectionKey, ...]] = {
    "business": ("background", "users", "value"),
    "scenario": ("users", "scenarios", "interaction"),
    "technical": ("features", "implementation", "risks"),
    "full": (),
}

# 各模式侧重方向的"写深"指引
EMPHASIS_LEAD: dict[str, str] = {
    "business": "写深论证与可衡量指标：值不值得做、目标结果如何被度量",
    "scenario": "写深流程与体验：具体步骤、用户动作、异常与失败处理",
    "technical": "写深可行性与交付：依赖与集成、验证方式、边界与不做项",
}


def emphasis_for(mode: str) -> tuple[SectionKey, ...]:
    """模式 → 侧重部分；未知模式按 full 处理（无侧重）。"""
    return MODE_EMPHASIS.get(mode, ())


def emphasis_block(decision: RouteDecision) -> str:
    """把路由决策格式化成行动项 payload 里的【本次侧重】说明。

    Routing 只影响篇幅与注意力（§3.1），不改九步结构（§3.4）：
    其余部分仍要求完整，只是收敛篇幅。
    """
    keys = emphasis_for(decision.mode)
    if not keys:
        return ""
    lead = EMPHASIS_LEAD.get(decision.mode, "写深具体判断")
    return (
        f"讨论模式：{decision.mode}（模型判断，置信度 {decision.confidence:.2f}；"
        f"{decision.reason[:60]}）\n"
        f"侧重的部分：{'、'.join(keys)}——{lead}。\n"
        f"其余部分保持完整但收敛篇幅，不要为凑字数展开。"
    )


def recognize_intent(
    user_text: str,
    *,
    case_text: str = "",
    explicit_mode: str | None = None,
    threshold: float = 0.6,
    generator: SectionGenerator | None = None,
) -> RouteDecision:
    """意图识别函数：用户输入 → 讨论模式（§3.2 三条不确定性规则的工程落地）。

    - ``explicit_mode``：用户显式指定模式——工程裁决，优先级最高，
      不发起模型请求；
    - 模型返回非法 mode / 越界 confidence：schema 拒绝（真实路径内
      Agently 已按 instruct 重试过一轮，仍失败抛 ``ModelOutputError``）；
    - ``confidence < threshold``（信号不足、置信度低）：退回 ``full``，
      保留原始置信度并在 reason 里说明，把选择权交回用户（§3.2）。
    """
    if explicit_mode is not None:
        if explicit_mode not in ROUTE_MODES:
            raise ValueError(
                f"显式模式必须是 {ROUTE_MODES} 之一，收到: {explicit_mode!r}"
            )
        return RouteDecision(
            mode=explicit_mode, confidence=1.0,
            reason="用户显式指定，工程直接采纳",
        )

    router = generator or IntentGenerator()
    decision = router.request_decision(user_text, case_text)
    if decision.confidence < threshold:
        kept_reason = decision.reason[:140]
        return RouteDecision(
            mode="full",
            confidence=decision.confidence,
            reason=f"{kept_reason}（置信度低于 {threshold}，本次按完整方案处理）",
        )
    return decision
