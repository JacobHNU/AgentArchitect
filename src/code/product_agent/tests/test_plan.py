"""第 4 章 Plan 的离线测试：文书契约、make_plan 边界、计划编译与部分交付。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.code.product_agent.assemble import (
    MissingSectionsError,
    assemble_delivery,
    to_markdown,
)
from src.code.product_agent.case import DEFAULT_TITLE, MEETING_ASSISTANT_BRIEF
from src.code.product_agent.contracts import (
    SECTION_KEYS,
    PlanDocument,
    RouteDecision,
    SectionDraft,
)
from src.code.product_agent.decompose import default_decomposition
from src.code.product_agent.model import ModelOutputError, SectionGenerator
from src.code.product_agent.plan import derive_items, make_plan
from src.code.product_agent.pipeline import rerun_section, run_pipeline

# §4.2 的 business 例子：覆盖 5 部分，暂不展开功能/交互/实现
BUSINESS_PLAN = {
    "goal": "产出一份可用于老板评审的产品方案",
    "mode": "business",
    "sections": ["background", "users", "value", "scenarios", "risks"],
    "order": ["background", "users", "value", "scenarios", "risks"],
    "questions": ["目标用户是项目经理还是团队负责人？"],
    "deliverable": "Markdown 方案 + 一页摘要",
    "acceptance": ["背景有可衡量目标", "目标用户与场景具体", "商业价值有衡量指标"],
}

ROUTE = RouteDecision(mode="business", confidence=0.96, reason="显式关注投入产出")


def _content(tag: str) -> str:
    return f"{tag}的具体结论。" + "细" * 100


class PlanFakeGenerator(SectionGenerator):
    """离线伪生成器：同时伪造 Plan 请求与行动项请求。"""

    def __init__(self, plan_payload=None, fail_ids=()):
        super().__init__()
        self.plan_payload = plan_payload
        self.fail_ids = set(fail_ids)
        self.requests: list[tuple[str, dict[str, str], str | None]] = []
        self.plan_calls: list[str] = []

    def request_plan_document(self, payload):
        self.plan_calls.append(payload[:40])
        if self.plan_payload is None:
            raise ModelOutputError("罐头失败")
        return PlanDocument.model_validate(self.plan_payload)

    def request_sections(self, item, case_text, upstream, emphasis=None):
        self.requests.append((item.id, dict(upstream), emphasis))
        if item.id in self.fail_ids:
            raise ModelOutputError("罐头失败")
        return {key: SectionDraft(key=key, summary=f"{item.id} 的 {key} 概要",
                                  content=_content(f"{item.id}-{key}"))
                for key in item.sections}


class TestPlanDocument:
    def test_business_example_validates(self):
        plan = PlanDocument.model_validate(BUSINESS_PLAN)
        assert plan.order[0] == "background"
        assert len(plan.questions) == 1

    def test_order_must_be_permutation(self):
        bad = {**BUSINESS_PLAN, "order": ["background", "users", "value", "scenarios"]}
        with pytest.raises(ValidationError, match="置换"):
            PlanDocument.model_validate(bad)

    def test_sections_must_be_known_keys(self):
        bad = {**BUSINESS_PLAN, "sections": BUSINESS_PLAN["sections"] + ["pricing"]}
        with pytest.raises(ValidationError):
            PlanDocument.model_validate(bad)

    def test_questions_capped_at_two(self):
        bad = {**BUSINESS_PLAN, "questions": ["q1", "q2", "q3"]}
        with pytest.raises(ValidationError):
            PlanDocument.model_validate(bad)


class TestDeriveItems:
    def test_business_plan_derives_three_items(self):
        plan = PlanDocument.model_validate(BUSINESS_PLAN)
        derived = derive_items(default_decomposition(), plan)
        assert [it.id for it in derived] == ["T1", "T2", "T4"]
        t4 = derived[2]
        assert t4.sections == ["risks"]                     # implementation 被裁掉
        assert set(t4.output_spec) == {"risks"}
        assert t4.depends_on == ["T1", "T2"]                # T3 不在，依赖重映射

    def test_item_inner_keys_follow_plan_order(self):
        plan = PlanDocument.model_validate({
            **BUSINESS_PLAN, "order": ["users", "background", "value", "scenarios", "risks"],
        })
        derived = derive_items(default_decomposition(), plan)
        assert derived[0].sections == ["users", "background"]

    def test_full_plan_keeps_all_items(self):
        plan = PlanDocument.model_validate({
            **BUSINESS_PLAN,
            "sections": list(SECTION_KEYS), "order": list(SECTION_KEYS),
        })
        derived = derive_items(default_decomposition(), plan)
        assert [it.id for it in derived] == ["T1", "T2", "T3", "T4"]


class TestMakePlan:
    def test_make_plan_ok(self):
        gen = PlanFakeGenerator(plan_payload=BUSINESS_PLAN)
        plan = make_plan(MEETING_ASSISTANT_BRIEF, user_text="值不值得做？",
                         decision=ROUTE, generator=gen)
        assert plan.mode == "business"
        assert gen.plan_calls  # 请求留痕

    def test_mode_change_rejected_and_retried(self):
        flipped = {**BUSINESS_PLAN, "mode": "scenario"}
        calls = {"n": 0}

        class FlipGen(PlanFakeGenerator):
            def request_plan_document(self, payload):
                calls["n"] += 1
                return PlanDocument.model_validate(flipped)

        with pytest.raises(ModelOutputError, match="路由视角"):
            make_plan(MEETING_ASSISTANT_BRIEF, user_text="x",
                      decision=ROUTE, generator=FlipGen())
        assert calls["n"] == 2  # max_attempts=2


class TestPlanDrivenPipeline:
    def test_partial_execution_and_delivery(self):
        plan = PlanDocument.model_validate(BUSINESS_PLAN)
        gen = PlanFakeGenerator()
        run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                           generator=gen, plan=plan)
        # 只请求了派生行动项（T3 不发请求）
        assert [i for i, _, _ in gen.requests] == ["T1", "T2", "T4"]
        assert set(run.results) == set(plan.sections)
        delivery = run.delivery
        assert [s.key for s in delivery.sections] == plan.order
        assert delivery.pending == ["features", "interaction", "implementation"]
        assert delivery.questions == plan.questions
        assert "暂不展开" in run.document and "需要先确认" in run.document
        assert run.plan_document is plan and run.decision is None
        assert run.plan is None  # 非 Plan 模式才有完整八部分

    def test_assemble_delivery_missing_covered_section(self):
        plan = PlanDocument.model_validate(BUSINESS_PLAN)
        results = {k: _content(k) for k in plan.sections}
        del results["risks"]
        with pytest.raises(MissingSectionsError):
            assemble_delivery(results, {}, plan, title=DEFAULT_TITLE)

    def test_rerun_rejects_uncovered_section(self):
        plan = PlanDocument.model_validate(BUSINESS_PLAN)
        gen = PlanFakeGenerator()
        run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                           generator=gen, plan=plan)
        with pytest.raises(ValueError, match="不在本轮 Plan 覆盖范围"):
            rerun_section(run, MEETING_ASSISTANT_BRIEF, key="features",
                          generator=PlanFakeGenerator())

    def test_rerun_covered_section_only_requests_target(self):
        plan = PlanDocument.model_validate(BUSINESS_PLAN)
        run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                           generator=PlanFakeGenerator(), plan=plan)
        gen2 = PlanFakeGenerator()
        rerun = rerun_section(run, MEETING_ASSISTANT_BRIEF, key="risks",
                              generator=gen2)
        assert [i for i, _, _ in gen2.requests] == ["T4"]
        assert rerun.delivery is not None
        assert [s.key for s in rerun.delivery.sections] == plan.order
        assert rerun.results["background"] == run.results["background"]
