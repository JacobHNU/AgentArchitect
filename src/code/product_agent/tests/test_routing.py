"""意图识别（Routing）的离线测试：显式指定、非法输出拒绝、低置信度兜底。

全部走注入的伪 requester，不碰网络。
"""

from __future__ import annotations

import pytest

from src.code.product_agent.model import ModelOutputError
from src.code.product_agent.routing import (
    ROUTE_MODES,
    IntentGenerator,
    RouteDecision,
    emphasis_block,
    emphasis_for,
    recognize_intent,
)


def _router_with(payload: dict) -> IntentGenerator:
    return IntentGenerator(requester=lambda p, i: payload)


def test_route_decision_rejects_illegal_mode():
    with pytest.raises(ValueError):
        RouteDecision(mode="marketing", confidence=0.9, reason="r")

    with pytest.raises(ValueError):
        RouteDecision(mode="business", confidence=1.5, reason="r")

    with pytest.raises(ValueError):
        RouteDecision(mode="business", confidence=0.9, reason="r" * 201)


def test_explicit_mode_bypasses_model():
    def explode(payload: str, instruct: str) -> dict:
        raise AssertionError("显式指定模式不应发起模型请求")

    gen = IntentGenerator(requester=explode)
    decision = recognize_intent("随便", explicit_mode="technical", generator=gen)
    assert decision.mode == "technical"
    assert decision.confidence == 1.0
    assert "显式指定" in decision.reason

    with pytest.raises(ValueError, match="显式模式"):
        recognize_intent("随便", explicit_mode="bizdev")


def test_model_output_illegal_mode_raises():
    gen = _router_with({"mode": "marketing", "confidence": 0.9, "reason": "r"})
    with pytest.raises(ModelOutputError):
        recognize_intent("能不能接飞书的开放平台？", generator=gen)


def test_route_business_example():
    # §3.2 例子一：显式关注价值与投入
    gen = _router_with({"mode": "business", "confidence": 0.9,
                        "reason": "用户明确要求论证值不值得做与预算"})
    decision = recognize_intent("先帮我论证一下这个产品值不值得做，预算大概多少。",
                                generator=gen)
    assert decision.mode == "business"
    assert gen.calls[0]["kind"] == "route"
    assert "【用户输入】" in gen.calls[0]["payload"]


def test_low_confidence_falls_back_to_full():
    # §3.2 规则：信号不足 → 退回 full，不要硬猜
    gen = _router_with({"mode": "scenario", "confidence": 0.35,
                        "reason": "只有一句模糊需求"})
    decision = recognize_intent("帮我看看这个东西", generator=gen)
    assert decision.mode == "full"
    assert decision.confidence == 0.35          # 保留原始置信度
    assert "完整方案" in decision.reason

    # 高置信度原样通过
    gen2 = _router_with({"mode": "technical", "confidence": 0.88, "reason": "关注集成"})
    assert recognize_intent("我们已经有飞书，能不能直接接它的开放平台？",
                            generator=gen2).mode == "technical"


def test_threshold_is_configurable():
    gen = _router_with({"mode": "business", "confidence": 0.7, "reason": "r"})
    assert recognize_intent("x", threshold=0.6, generator=gen).mode == "business"
    assert recognize_intent("x", threshold=0.8, generator=gen).mode == "full"


def test_route_modes_constant():
    assert set(ROUTE_MODES) == {"business", "scenario", "technical", "full"}


def test_emphasis_mapping():
    # §3.1：模式 → 应占更大篇幅的部分
    assert emphasis_for("business") == ("background", "users", "value")
    assert emphasis_for("scenario") == ("users", "scenarios", "interaction")
    assert emphasis_for("technical") == ("features", "implementation", "risks")
    assert emphasis_for("full") == ()
    assert emphasis_for("unknown") == ()  # 未知模式按 full 处理


def test_emphasis_block_content():
    decision = RouteDecision(mode="technical", confidence=0.92, reason="关注集成")
    block = emphasis_block(decision)
    assert "technical" in block
    assert "features、implementation、risks" in block
    assert "收敛篇幅" in block  # 其余部分保持完整但收敛（§3.4：不改结构）

    assert emphasis_block(RouteDecision(mode="full", confidence=0.5, reason="r")) == ""


def test_route_decision_lives_in_contracts():
    # 契约统一放 contracts.py，routing 只是再导出
    from src.code.product_agent.contracts import ROUTE_MODES as M
    from src.code.product_agent.contracts import RouteDecision as D

    assert D is RouteDecision and M is ROUTE_MODES
