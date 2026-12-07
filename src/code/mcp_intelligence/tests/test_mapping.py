"""08 课：Host 映射纯函数测试（不依赖 fastmcp，用假协议对象）。"""

from __future__ import annotations

from types import SimpleNamespace

from src.code.mcp_intelligence.mapping import (
    result_to_observation,
    tool_error_to_observation,
    tools_to_infos,
)


def test_tools_to_infos_projects_model_view():
    tool = SimpleNamespace(
        name="search_news",
        description="搜索新闻",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
    )

    infos = tools_to_infos([tool])

    assert infos == [
        {
            "name": "search_news",
            "description": "搜索新闻",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        }
    ]


def test_result_to_observation_wraps_data():
    result = SimpleNamespace(data={"sum": 5})

    observation = result_to_observation("add", result)

    assert observation.ok is True
    assert observation.data == {"sum": 5}
    assert observation.action_id == "mcp_add"
    assert observation.meta["source"] == "mcp"


def test_tool_error_to_observation_converges_failure():
    observation = tool_error_to_observation("browse", ValueError("非法 URL"))

    assert observation.ok is False
    assert observation.error == "tool_error: 非法 URL"
    assert observation.data is None
