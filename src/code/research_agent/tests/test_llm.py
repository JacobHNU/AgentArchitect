"""真实 LLM 适配层单元测试（不发起网络请求）。"""

from __future__ import annotations

import json

import pytest

from src.code.research_agent.contracts import LoopState
from src.code.research_agent.llm import AgentlyModel, normalize_proposal
from src.code.research_agent.tools import FetchPageTool, SearchNewsTool, ToolRegistry


def test_normalize_action_with_dict_arguments():
    proposal = normalize_proposal(
        {
            "thought": "先搜索",
            "kind": "action",
            "action": "search_news",
            "arguments": {"query": "openai"},
            "answer": "",
        }
    )
    assert proposal.kind == "action"
    assert proposal.action == "search_news"
    assert proposal.arguments == {"query": "openai"}


def test_normalize_action_with_json_string_arguments():
    proposal = normalize_proposal(
        {
            "kind": "action",
            "action": "search_news",
            "arguments": '{"query": "openai", "days": 7}',
        }
    )
    assert proposal.arguments == {"query": "openai", "days": 7}


def test_normalize_final():
    proposal = normalize_proposal(
        {
            "kind": "final",
            "answer": "结论。来源：https://example.com/a",
            "thought": "证据足够",
        }
    )
    assert proposal.kind == "final"
    assert "https://example.com/a" in proposal.answer


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "action", "arguments": {}},
        {"kind": "final", "answer": ""},
        {"kind": "unknown"},
        {"kind": "action", "action": "search_news", "arguments": "not-json"},
    ],
)
def test_normalize_rejects_invalid_payload(payload):
    with pytest.raises(ValueError):
        normalize_proposal(payload)


def test_normalize_truncates_thought():
    proposal = normalize_proposal(
        {"kind": "final", "answer": "ok", "thought": "x" * 300}
    )
    assert len(proposal.thought) == 240


def test_build_payload_exposes_tools_and_goal():
    registry = ToolRegistry([SearchNewsTool(), FetchPageTool()])
    model = AgentlyModel(registry)
    state = LoopState(goal="调研 OpenAI", max_steps=4)

    payload, instruct = model.build_payload(state)
    view = json.loads(payload)

    assert view["goal"] == "调研 OpenAI"
    assert view["remaining_steps"] == 4
    assert [tool["name"] for tool in view["tools"]] == ["search_news", "fetch_page"]
    assert "最终答案" in instruct
