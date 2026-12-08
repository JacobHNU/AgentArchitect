"""E1：MCPToolAdapter——tool → 07 的 ActionSpec（离线 fake client）。"""

from __future__ import annotations

import asyncio

import pytest

from src.code.action_manager.manager import ActionManager, ActionSpec
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.bridge import Observation
from src.code.mcp_agent.fakes import FakeClient, make_result, sample_tools


def _adapt(tool: dict, server: str = "alpha") -> ActionSpec:
    return MCPToolAdapter(server, FakeClient([tool])).adapt(tool)


def test_adapt_maps_four_fields():
    search = sample_tools()[0]
    spec = _adapt(search)

    assert spec.name == "alpha.search"
    assert spec.description == "alpha：搜索新闻"
    assert spec.parameters is search["inputSchema"]  # inputSchema 原样保留，不做二次推导
    assert spec.args_model is None
    assert asyncio.iscoroutinefunction(spec.func)


def test_adapted_spec_is_07_action_spec_with_source_info():
    spec = _adapt(sample_tools()[0])

    assert isinstance(spec, ActionSpec)  # 不是另一种 spec：可以直接 register 进 ActionManager
    assert spec.source == "mcp"
    assert spec.server == "alpha"
    assert spec.available is True
    assert spec.read_only is True


def test_adapted_specs_register_into_action_manager_without_conversion():
    tools = sample_tools()
    manager = ActionManager()

    for spec in MCPToolAdapter("alpha", FakeClient(tools)).adapt_all(tools):
        manager.register(
            spec.func,
            name=spec.name,
            description=spec.description,
            schema=spec.parameters,
            source=spec.source,
            server=spec.server,
            read_only=spec.read_only,
        )

    assert manager.names() == ["alpha.search", "alpha.browse", "alpha.save"]
    assert set(manager.get_infos("alpha.search")[0]) == {"name", "description", "parameters"}


def test_model_view_has_same_shape_as_action_manager():
    manager = ActionManager()

    @manager.register
    def local_search(query: str) -> dict:
        """本地搜索。"""
        return {"query": query}

    local_view = manager.get_infos("local_search")[0]
    remote_view = _adapt(sample_tools()[0]).model_view()

    assert set(remote_view) == set(local_view) == {"name", "description", "parameters"}
    assert remote_view["parameters"] == sample_tools()[0]["inputSchema"]
    assert remote_view["parameters"]["required"] == ["query"]


def test_read_only_hint_defaults_to_false():
    read = _adapt(sample_tools()[0])
    write = _adapt(sample_tools()[2])

    assert read.read_only is True
    assert write.read_only is False  # 未声明 readOnlyHint：按写工具对待


def test_read_only_hint_supports_sdk_object_annotations():
    from types import SimpleNamespace

    tool = SimpleNamespace(
        name="search",
        description="搜索",
        input_schema={"type": "object", "properties": {}},
        annotations=SimpleNamespace(read_only_hint=True),
    )
    spec = MCPToolAdapter("alpha", FakeClient([])).adapt(tool)

    assert spec.name == "alpha.search"
    assert spec.read_only is True
    assert spec.parameters == {"type": "object", "properties": {}}


def test_server_name_must_form_a_namespace():
    with pytest.raises(ValueError):
        MCPToolAdapter("tech.news", FakeClient([]))
    with pytest.raises(ValueError):
        MCPToolAdapter("", FakeClient([]))


def test_duplicate_tool_names_in_one_server_are_rejected():
    search = sample_tools()[0]
    with pytest.raises(ValueError):
        MCPToolAdapter("alpha", FakeClient([])).adapt_all([search, search])


def test_load_reads_list_tools():
    async def run():
        client = FakeClient(sample_tools())
        return await MCPToolAdapter("alpha", client).load()

    specs = asyncio.run(run())
    assert [spec.name for spec in specs] == ["alpha.search", "alpha.browse", "alpha.save"]


def test_func_calls_remote_tool_and_returns_observation():
    async def run():
        client = FakeClient(sample_tools(), {"search": make_result({"items": [{"title": "GPT-5.2"}]})})
        spec = MCPToolAdapter("alpha", client).adapt(sample_tools()[0])
        observation = await spec.func(query="openai")  # 与本地函数同形：func(**arguments)
        return client.calls, observation

    calls, observation = asyncio.run(run())
    assert calls == [("search", {"query": "openai"})]  # 参数去掉命名空间后原样发给 Server
    assert isinstance(observation, Observation)
    assert observation.ok is True
    assert observation.data == {"items": [{"title": "GPT-5.2"}]}
    assert observation.action_id == "mcp_alpha_search"
    assert observation.meta["untrusted"] is True
