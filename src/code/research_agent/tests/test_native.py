"""E6：原生 function calling 协议对照测试。"""

from __future__ import annotations

import json

import pytest

from src.code.research_agent.contracts import Observation
from src.code.research_agent.native import (
    contract_coverage,
    parse_openai_tool_call,
    to_openai_tool,
    to_openai_tool_message,
    to_openai_tools,
)
from src.code.research_agent.tools import FetchPageTool, SearchNewsTool


def test_e6_tool_schema_is_native_compatible():
    spec = SearchNewsTool.spec
    native = to_openai_tool(spec)

    assert native["type"] == "function"
    function = native["function"]
    assert function["name"] == "search_news"
    assert function["description"] == spec.description
    assert function["strict"] is True
    assert function["parameters"] == spec.parameters
    assert "query" in function["parameters"]["properties"]


def test_e6_parse_tool_call_keeps_provider_id_for_audit():
    raw = {
        "id": "call_abc",
        "type": "function",
        "function": {
            "name": "search_news",
            "arguments": json.dumps({"query": "openai", "days": 7}),
        },
    }
    call = parse_openai_tool_call(raw, step=2)

    assert call.action_id == "act_2"
    assert call.provider_call_id == "call_abc"
    assert call.name == "search_news"
    assert call.arguments == {"query": "openai", "days": 7}


def test_e6_invalid_arguments_json_raises():
    raw = {"id": "call_1", "function": {"name": "search_news", "arguments": "{not json"}}
    with pytest.raises(ValueError):
        parse_openai_tool_call(raw)

    with pytest.raises(ValueError):
        parse_openai_tool_call({"id": "call_1", "function": {}})


def test_e6_coverage_reports_lossy_fields():
    specs = [SearchNewsTool.spec, FetchPageTool.spec]
    report = contract_coverage(specs)

    assert report["specs"] == 2
    assert report["name_roundtrip"] is True
    assert "parameters" in report["native_fields"]
    assert "side_effect" in report["lossy_fields"]
    assert "timeout_s" in report["lossy_fields"]
    assert "tags" in report["lossy_fields"]


def test_e6_tool_message_roundtrip():
    observation = Observation(action_id="act_1", ok=True, data={"items": []})
    message = to_openai_tool_message(observation, "call_abc")

    assert message["role"] == "tool"
    assert message["tool_call_id"] == "call_abc"
    payload = json.loads(message["content"])
    assert payload == {"ok": True, "data": {"items": []}, "error": None}


def test_e6_tools_list_conversion():
    tools = to_openai_tools([SearchNewsTool.spec, FetchPageTool.spec])
    assert [tool["function"]["name"] for tool in tools] == ["search_news", "fetch_page"]
