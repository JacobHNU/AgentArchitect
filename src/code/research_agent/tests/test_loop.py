"""E1 / E3 / E10 测试。"""

from __future__ import annotations

import asyncio

from src.code.research_agent.contracts import ActionProposal
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.loop import extract_urls, run_loop
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.tools import BoomTool, FetchPageTool, SearchNewsTool, ToolRegistry


def make_dispatcher() -> Dispatcher:
    return Dispatcher(ToolRegistry([SearchNewsTool(), FetchPageTool(), BoomTool()]))


def run(model: ScriptedModel, max_steps: int = 6, require_citations: bool = True):
    return asyncio.run(
        run_loop(
            "调研 OpenAI 最近发布的模型",
            model,
            make_dispatcher(),
            max_steps=max_steps,
            require_citations=require_citations,
        )
    )


def search() -> ActionProposal:
    return ActionProposal(
        kind="action",
        action="search_news",
        arguments={"query": "openai", "days": 7},
    )


def fetch() -> ActionProposal:
    return ActionProposal(
        kind="action",
        action="fetch_page",
        arguments={"url": "https://example.com/openai-gpt52"},
    )


def final(url: str = "https://example.com/openai-gpt52") -> ActionProposal:
    return ActionProposal(
        kind="final",
        answer=f"OpenAI 发布 GPT-5.2。来源：{url}",
    )


def test_e1_direct_final():
    state = run(ScriptedModel([final()]), require_citations=False)
    assert state.status == "final"
    assert state.step == 0
    assert state.error is None


def test_e1_search_fetch_final():
    state = run(ScriptedModel([search(), fetch(), final()]))
    assert state.status == "final"
    assert state.step == 2
    assert state.actions[0].name == "search_news"
    assert state.actions[1].name == "fetch_page"
    assert state.observations[0].ok is True
    assert state.observations[1].ok is True


def test_e1_max_steps_failed():
    state = run(ScriptedModel([search()]), max_steps=1)
    assert state.status == "failed"
    assert state.error == "max_steps"
    assert state.step == 1


def test_e1_repeated_action_stops():
    state = run(ScriptedModel([search(), search()]))
    assert state.status == "failed"
    assert state.error == "repeated_action"
    assert state.step == 1


def test_e3_unknown_tool_recovers():
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="not_a_tool", arguments={}),
            search(),
            final(),
        ]
    )
    state = run(model)
    assert state.status == "final"
    assert state.observations[0].ok is False
    assert "unknown_tool" in state.observations[0].error


def test_e3_invalid_arguments_recovers():
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="search_news", arguments={"query": "openai", "days": 999}),
            search(),
            final(),
        ]
    )
    state = run(model)
    assert state.status == "final"
    assert "invalid_arguments" in state.observations[0].error


def test_e3_tool_error_recovers():
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="boom", arguments={}),
            search(),
            final(),
        ]
    )
    state = run(model)
    assert state.status == "final"
    assert state.observations[0].ok is False
    assert "tool_error" in state.observations[0].error


def test_e10_forged_citation_rejected():
    model = ScriptedModel([search(), final("https://fake.example.com/news")])
    state = run(model)
    assert state.status == "failed"
    assert "citation_not_in_observations" in state.error


def test_e10_valid_citation_accepted():
    model = ScriptedModel([search(), final()])
    state = run(model)
    assert state.status == "final"
    assert state.final_answer and "https://example.com/openai-gpt52" in state.final_answer


def test_e10_extract_urls_handles_cjk_punctuation():
    text = "来源（https://example.com/openai-gpt52）的最新内容，OpenAI。"
    assert extract_urls(text) == ["https://example.com/openai-gpt52"]
