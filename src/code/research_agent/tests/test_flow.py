"""E2：TriggerFlow 版本 ReAct 回路测试。"""

from __future__ import annotations

import asyncio

from src.code.research_agent.contracts import ActionProposal
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.flow import run_flow
from src.code.research_agent.loop import run_loop
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.tools import BoomTool, FetchPageTool, SearchNewsTool, ToolRegistry


GOAL = "调研 OpenAI 最近发布的模型"


def make_dispatcher() -> Dispatcher:
    return Dispatcher(ToolRegistry([SearchNewsTool(), FetchPageTool(), BoomTool()]))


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
    return ActionProposal(kind="final", answer=f"OpenAI 发布 GPT-5.2。来源：{url}")


def flow(proposals: list[ActionProposal], max_steps: int = 6, require_citations: bool = True):
    return asyncio.run(
        run_flow(
            GOAL,
            ScriptedModel(proposals),
            make_dispatcher(),
            max_steps=max_steps,
            require_citations=require_citations,
        )
    )


def test_e2_behaves_like_e1_search_fetch_final():
    e1 = asyncio.run(
        run_loop(GOAL, ScriptedModel([search(), fetch(), final()]), make_dispatcher())
    )
    e2, events = flow([search(), fetch(), final()])

    assert e2.status == e1.status == "final"
    assert e2.step == e1.step == 2
    assert [action.name for action in e2.actions] == [action.name for action in e1.actions]
    assert [item.ok for item in e2.observations] == [item.ok for item in e1.observations]
    assert e2.final_answer == e1.final_answer

    assert [event.name for event in events] == [
        "model_requested",
        "action_proposed",
        "action_validated",
        "tool_executed",
        "observation_added",
        "model_requested",
        "action_proposed",
        "action_validated",
        "tool_executed",
        "observation_added",
        "model_requested",
        "final_ready",
    ]


def test_e2_unknown_tool_becomes_observation_and_recovers():
    proposal = ActionProposal(kind="action", action="not_a_tool", arguments={})
    state, events = flow([proposal, search(), final()])

    assert state.status == "final"
    assert state.observations[0].ok is False
    assert "unknown_tool" in state.observations[0].error

    # 非法命令没有进入 tool_executed，只停在 action_validated(ok=False)
    invalid_events = [
        event for event in events if event.name == "action_validated" and not event.detail["ok"]
    ]
    assert len(invalid_events) == 1
    first_step_tool_events = [
        event
        for event in events
        if event.name == "tool_executed" and event.step == 0
    ]
    assert first_step_tool_events == []


def test_e2_repeated_action_stops():
    state, events = flow([search(), search()])

    assert state.status == "failed"
    assert state.error == "repeated_action"
    assert state.step == 1
    assert events[-1].name == "stopped"


def test_e2_max_steps_failed():
    state, _ = flow([search()], max_steps=1)

    assert state.status == "failed"
    assert state.error == "max_steps"
    assert state.step == 1


def test_e2_forged_citation_rejected():
    state, _ = flow([search(), final("https://fake.example.com/news")])

    assert state.status == "failed"
    assert "citation_not_in_observations" in state.error
