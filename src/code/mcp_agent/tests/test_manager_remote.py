"""09 课对 07 ActionManager 的扩展：远程 action 注册、可用性、替换、Observation 透传。

07 原有的 19 个测试不变（见 action_manager/tests/test_manager.py）；
这里只测 09 新增的能力，并确认它们对本地 action 是向后兼容的。
"""

from __future__ import annotations

import asyncio

import pytest

from src.code.action_manager.manager import ActionManager
from src.code.research_agent.contracts import Observation

SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}


def echo(**arguments) -> dict:
    return {"echo": arguments}


def register_remote(
    manager: ActionManager,
    name: str = "technews.search",
    *,
    server: str | None = "technews",
    read_only: bool | None = True,
    description: str = "远程搜索",
    schema: dict | None = None,
    func=None,
    replace: bool = False,
):
    return manager.register(
        func or echo,
        name=name,
        description=description,
        schema=SCHEMA if schema is None else schema,
        source="mcp",
        server=server,
        read_only=read_only,
        replace=replace,
    )


def register_local(manager: ActionManager, name: str) -> None:
    def local(query: str) -> dict:
        """本地函数。"""
        return {"query": query}

    local.__name__ = name
    manager.register(local)


# ---------------------------------------------------------------- 注册

def test_register_with_schema_keeps_server_schema_verbatim():
    manager = ActionManager()
    register_remote(manager)

    spec = manager.get("technews.search")
    assert spec.args_model is None  # 不转成 pydantic 再生成一次
    assert spec.parameters is SCHEMA  # Server 的 inputSchema 原样保留
    assert spec.source == "mcp"
    assert spec.server == "technews"
    assert spec.read_only is True


def test_local_action_keeps_four_core_fields_and_defaults():
    manager = ActionManager()
    register_local(manager, "summarize")

    spec = manager.get("summarize")
    assert spec.source == "local"
    assert spec.server is None
    assert spec.read_only is None  # 本地函数没有声明读写
    assert spec.available is True
    assert spec.schema is None
    assert spec.args_model is not None
    assert spec.parameters["required"] == ["query"]


def test_remote_registration_reuses_duplicate_rejection():
    manager = ActionManager()
    register_remote(manager)

    with pytest.raises(ValueError, match="已存在"):
        register_remote(manager)


def test_remote_action_without_description_is_registered_but_local_is_not():
    manager = ActionManager()
    register_remote(manager, description="")  # 描述由 Server 负责，Host 不补写

    assert manager.get("technews.search").description == ""

    def no_doc(query: str) -> dict:
        return {"query": query}

    with pytest.raises(ValueError):
        manager.register(no_doc)  # 本地函数仍然必须有描述


def test_replace_swaps_definition_and_keeps_position():
    manager = ActionManager()
    register_local(manager, "summarize")
    register_remote(manager)
    register_local(manager, "format_brief")
    new_schema = {"type": "object", "properties": {"query": {"type": "string"}, "days": {"type": "integer"}}}

    register_remote(
        manager,
        description="新描述",
        schema=new_schema,
        func=lambda **a: {"new": True},
        replace=True,  # 刷新时替换同名定义
    )

    assert manager.names() == ["summarize", "technews.search", "format_brief"]  # 位置不变
    spec = manager.get("technews.search")
    assert spec.description == "新描述"
    assert spec.parameters is new_schema
    assert asyncio.run(manager.call("technews.search", {"query": "x", "days": 3})).data == {"new": True}


def test_replace_without_existing_name_registers_normally():
    manager = ActionManager()

    manager.register(echo, name="fresh", description="新 action", schema=SCHEMA, replace=True)

    assert manager.names() == ["fresh"]


# ---------------------------------------------------------------- 可用性

def test_call_unavailable_action_returns_failed_observation_without_calling():
    called = []

    async def remote(**arguments) -> dict:
        called.append(arguments)
        return {"echo": arguments}

    manager = ActionManager()
    register_remote(manager, func=remote)
    manager.mark_unavailable("technews.search", "removed_by_server")

    observation = asyncio.run(manager.call("technews.search", {"query": "x"}))

    assert observation.ok is False
    assert observation.error == "tool_unavailable: removed_by_server"
    assert observation.meta["layer"] == "availability"
    assert observation.meta["server"] == "technews"
    assert called == []  # 请求没有发出


def test_mark_available_restores_single_action():
    manager = ActionManager()
    register_remote(manager)
    manager.mark_unavailable("technews.search", "refresh_failed")

    manager.mark_available("technews.search")

    spec = manager.get("technews.search")
    assert spec.available is True and spec.unavailable_reason is None


def test_mark_server_unavailable_affects_only_that_server():
    manager = ActionManager()
    register_local(manager, "summarize")
    register_remote(manager, "alpha.search", server="alpha")
    register_remote(manager, "beta.search", server="beta")

    manager.mark_server_unavailable("alpha", "transport_error")

    assert manager.names(available_only=True) == ["summarize", "beta.search"]
    assert manager.get("alpha.search").unavailable_reason == "transport_error"
    assert [(s["server"], s["status"]) for s in manager.servers()] == [("alpha", "unavailable"), ("beta", "available")]


def test_mark_server_available_restores_all_its_tools():
    manager = ActionManager()
    register_remote(manager, "alpha.search", server="alpha")
    register_remote(manager, "alpha.save", server="alpha", read_only=False)
    manager.mark_server_unavailable("alpha", "refresh_failed")

    manager.mark_server_available("alpha")

    assert manager.names(available_only=True, server="alpha") == ["alpha.search", "alpha.save"]
    assert all(manager.get(name).unavailable_reason is None for name in manager.names(server="alpha"))


def test_mark_server_unavailable_unknown_server_raises():
    with pytest.raises(KeyError):
        ActionManager().mark_server_unavailable("ghost", "reason")


def test_names_filters_by_availability_and_server():
    manager = ActionManager()
    register_local(manager, "summarize")
    register_remote(manager, "alpha.search", server="alpha")
    register_remote(manager, "beta.search", server="beta")
    manager.mark_unavailable("beta.search", "removed_by_server")

    assert manager.names() == ["summarize", "alpha.search", "beta.search"]  # 默认行为与 07 一致
    assert manager.names(available_only=True) == ["summarize", "alpha.search"]
    assert manager.names(server="beta") == ["beta.search"]
    assert len(manager) == 3


# ---------------------------------------------------------------- 读取

def test_write_names_lists_only_actions_declared_as_writes():
    manager = ActionManager()
    register_local(manager, "summarize")  # read_only=None：未声明，不计入
    register_remote(manager, "alpha.search", server="alpha", read_only=True)
    register_remote(manager, "alpha.save", server="alpha", read_only=False)
    register_remote(manager, "beta.save", server="beta", read_only=False)
    manager.mark_unavailable("beta.save", "removed_by_server")  # 不可用的写工具不进入审批集合

    assert manager.write_names() == {"alpha.save"}


def test_servers_reports_status_reason_and_counts():
    manager = ActionManager()
    register_local(manager, "summarize")  # 本地 action 不计入 Server
    register_remote(manager, "alpha.search", server="alpha")
    register_remote(manager, "alpha.save", server="alpha")
    manager.mark_unavailable("alpha.save", "removed_by_server")
    register_remote(manager, "beta.search", server="beta")
    manager.mark_server_unavailable("beta", "transport_error")

    assert manager.servers() == [
        {"server": "alpha", "status": "available", "reason": None, "tools": 2, "available_tools": 1},
        {"server": "beta", "status": "unavailable", "reason": "transport_error", "tools": 1, "available_tools": 0},
    ]


def test_get_infos_still_returns_view_for_unavailable_action():
    manager = ActionManager()
    register_remote(manager)
    manager.mark_unavailable("technews.search", "removed_by_server")

    assert [view["name"] for view in manager.get_infos("technews.search")] == ["technews.search"]


# ---------------------------------------------------------------- 调用

def test_call_passes_through_observation_returned_by_func():
    sentinel = Observation(action_id="mcp_alpha_search", ok=True, data={"items": []}, meta={"layer": "tool"})

    async def remote(**arguments) -> Observation:
        return sentinel

    manager = ActionManager()
    register_remote(manager, func=remote)

    assert asyncio.run(manager.call("technews.search", {"query": "x"})) is sentinel


def test_call_remote_failure_from_exception_keeps_action_error():
    async def broken(**arguments) -> dict:
        raise RuntimeError("kaboom")

    manager = ActionManager()
    register_remote(manager, func=broken)

    observation = asyncio.run(manager.call("technews.search", {"query": "x"}))
    assert observation.ok is False
    assert observation.error == "action_error: RuntimeError: kaboom"
