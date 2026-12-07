"""E11：换模型评测 harness 测试。"""

from __future__ import annotations

from src.code.research_agent.contracts import ActionProposal
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.eval import GoldenCase, compare_reports, evaluate
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.tools import FetchPageTool, SearchNewsTool, ToolRegistry


GOAL = "调研 OpenAI 最近发布的模型"


def search() -> ActionProposal:
    return ActionProposal(
        kind="action", action="search_news", arguments={"query": "openai", "days": 7}
    )


def fetch() -> ActionProposal:
    return ActionProposal(
        kind="action", action="fetch_page", arguments={"url": "https://example.com/openai-gpt52"}
    )


def final(url: str = "https://example.com/openai-gpt52") -> ActionProposal:
    return ActionProposal(kind="final", answer=f"OpenAI 发布 GPT-5.2。来源：{url}")


def make_cases() -> list[GoldenCase]:
    return [
        GoldenCase("search_fetch", GOAL, [search(), fetch(), final()]),
        GoldenCase("direct", GOAL, [final()], require_citations=False),
        GoldenCase("citation", GOAL, [search(), final()]),
    ]


def make_dispatcher() -> Dispatcher:
    return Dispatcher(ToolRegistry([SearchNewsTool(), FetchPageTool()]))


def strong_factory(case: GoldenCase) -> ScriptedModel:
    return ScriptedModel(case.proposals)


def weak_factory(case: GoldenCase) -> ScriptedModel:
    if case.name == "citation":
        return ScriptedModel([search(), final("https://fake.example.com/news")])
    if case.name == "direct":
        return ScriptedModel([search()])
    return ScriptedModel(case.proposals)


def test_e11_strong_model_passes_all_cases():
    report = evaluate("strong", make_cases(), strong_factory, make_dispatcher)

    assert report.total == 3
    assert report.passes == 3
    assert report.success_rate == 1.0
    assert report.citation_violations == 0


def test_e11_weak_model_has_lower_success_rate():
    report = evaluate("weak", make_cases(), weak_factory, make_dispatcher)

    assert report.passes == 1
    assert report.success_rate < 1.0
    assert report.citation_violations == 1


def test_e11_compare_reports_detects_winner():
    cases = make_cases()
    strong = evaluate("strong", cases, strong_factory, make_dispatcher)
    weak = evaluate("weak", cases, weak_factory, make_dispatcher)

    comparison = compare_reports(strong, weak, min_success_delta=0.2)

    assert comparison["winner"] == "strong"
    assert comparison["strong_not_worse"] is True
    assert comparison["success_delta"] > 0
    assert comparison["strong"]["success_rate"] == 1.0


def test_e11_empty_report_is_safe():
    report = evaluate("empty", [], strong_factory, make_dispatcher)

    assert report.total == 0
    assert report.success_rate == 0.0
    assert report.avg_steps == 0.0
