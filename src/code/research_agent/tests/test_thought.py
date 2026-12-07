"""E5：Thought 字段测试。"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from src.code.research_agent.contracts import (
    THOUGHT_MAX_CHARS,
    ActionCall,
    ActionProposal,
)
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.loop import proposal_signature, run_loop
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.tools import FetchPageTool, SearchNewsTool, ToolRegistry


def make_dispatcher() -> Dispatcher:
    return Dispatcher(ToolRegistry([SearchNewsTool(), FetchPageTool()]))


def test_e5_thought_is_optional():
    proposal = ActionProposal(
        kind="action", action="search_news", arguments={"query": "openai"}
    )
    assert proposal.thought == ""


def test_e5_thought_length_limit():
    with pytest.raises(ValidationError):
        ActionProposal(
            thought="x" * (THOUGHT_MAX_CHARS + 1),
            kind="action",
            action="search_news",
            arguments={"query": "openai"},
        )


def test_e5_thought_does_not_change_action_signature():
    first = ActionProposal(
        thought="先搜新闻",
        kind="action",
        action="search_news",
        arguments={"query": "openai"},
    )
    second = ActionProposal(
        thought="换个说法，但命令相同",
        kind="action",
        action="search_news",
        arguments={"query": "openai"},
    )
    assert proposal_signature(first) == proposal_signature(second)


def test_e5_thought_is_not_part_of_action_call():
    call = ActionCall(action_id="act_1", name="search_news", arguments={}, step=1)
    assert "thought" not in call.model_dump()

    with pytest.raises(ValidationError):
        ActionCall(action_id="act_1", name="search_news", arguments={}, step=1, thought="x")


def test_e5_same_command_with_different_thought_still_stops():
    model = ScriptedModel(
        [
            ActionProposal(
                thought="第一次",
                kind="action",
                action="search_news",
                arguments={"query": "openai"},
            ),
            ActionProposal(
                thought="第二次，理由不同但命令相同",
                kind="action",
                action="search_news",
                arguments={"query": "openai"},
            ),
        ]
    )
    state = asyncio.run(run_loop("调研", model, make_dispatcher()))
    assert state.status == "failed"
    assert state.error == "repeated_action"
    assert state.step == 1
