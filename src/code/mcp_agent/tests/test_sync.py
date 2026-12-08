"""E2 / E7：把 Server 的工具同步进 ActionManager——命名空间、冲突检测、刷新与失效、可见性。"""

from __future__ import annotations

import asyncio

import pytest

from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.fakes import FakeClient, make_result, sample_tools
from src.code.mcp_agent.sync import (
    ManagerDispatcher,
    palette_names,
    refresh_server,
    register_server,
    register_specs,
)
from src.code.research_agent.contracts import ActionCall


def _register(manager: ActionManager, server: str, tools=None) -> None:
    tools = tools if tools is not None else sample_tools(server)
    register_specs(manager, MCPToolAdapter(server, FakeClient(tools)).adapt_all(tools))


# ---------------------------------------------------------------- 登记与命名空间

def test_two_servers_with_same_raw_name_get_unique_names():
    manager = ActionManager()
    _register(manager, "alpha")
    _register(manager, "beta")

    assert manager.names(server="alpha") == ["alpha.search", "alpha.browse", "alpha.save"]
    assert manager.names(server="beta") == ["beta.search", "beta.browse", "beta.save"]
    assert len(set(manager.names())) == 6  # 同一个目录里名称唯一


def test_collision_with_local_action_is_detected_and_leaves_no_partial_write():
    manager = ActionManager()

    @manager.register(name="alpha.search", description="本地的同名 action")
    def local_search(query: str) -> dict:
        return {"query": query}

    with pytest.raises(ValueError, match="重名"):
        _register(manager, "alpha")

    assert manager.names() == ["alpha.search"]  # 失败不留半成品
    assert manager.get("alpha.search").source == "local"  # 本地定义没有被覆盖


def test_duplicate_server_registration_is_rejected():
    manager = ActionManager()
    _register(manager, "alpha")

    with pytest.raises(ValueError, match="已登记"):
        _register(manager, "alpha")  # 请用 refresh_server 刷新


def test_register_specs_rejects_specs_from_mixed_servers():
    manager = ActionManager()
    specs = MCPToolAdapter("alpha", FakeClient(sample_tools())).adapt_all(sample_tools())
    specs.append(MCPToolAdapter("beta", FakeClient(sample_tools())).adapt(sample_tools()[0]))

    with pytest.raises(ValueError):
        register_specs(manager, specs)


def test_one_directory_serves_local_and_remote_through_the_same_lookup():
    manager = ActionManager()

    @manager.register
    def summarize(items: list[str]) -> dict:
        """整理摘要。"""
        return {"count": len(items)}

    _register(manager, "alpha")

    names = ["alpha.search", "summarize", "alpha.save"]
    assert [view["name"] for view in manager.get_infos(names)] == names
    assert manager.get("summarize").source == "local"
    assert manager.get("alpha.search").source == "mcp"
    with pytest.raises(KeyError):
        manager.get_infos("alpha.delete_everything")


# ---------------------------------------------------------------- 刷新与失效

def test_refresh_reports_added_removed_changed_and_keeps_removed_unavailable():
    client = FakeClient(sample_tools()[:2])  # 初始只有 search / browse
    manager = ActionManager()
    adapter = MCPToolAdapter("alpha", client)
    report = asyncio.run(register_server(manager, adapter))
    assert report.added == ["alpha.search", "alpha.browse"]

    # Server 更新：browse 下线、search 改了描述、save 新增
    client.tools = [{**sample_tools()[0], "description": "新描述"}, sample_tools()[2]]
    report = asyncio.run(refresh_server(manager, adapter))

    assert report.added == ["alpha.save"]
    assert report.changed == ["alpha.search"]
    assert report.removed == ["alpha.browse"]
    assert report.unchanged == []
    assert manager.get("alpha.search").description == "新描述"  # changed：定义被替换

    observation = asyncio.run(manager.call("alpha.browse", {"url": "https://example.com"}))
    assert observation.ok is False
    assert observation.error == "tool_unavailable: removed_by_server"  # 旧提案不会 KeyError
    assert palette_names(manager) == ["alpha.search", "alpha.save"]


def test_refresh_failure_marks_unavailable_and_recovers():
    client = FakeClient(sample_tools())
    manager = ActionManager()
    adapter = MCPToolAdapter("alpha", client)
    asyncio.run(register_server(manager, adapter))

    client.connected = False
    report = asyncio.run(refresh_server(manager, adapter))

    assert report.status == "unavailable"
    assert "refresh_failed" in report.unavailable_reason
    assert palette_names(manager) == []  # 下线的 Server 不进入 palette

    client.connected = True
    report = asyncio.run(refresh_server(manager, adapter))

    assert report.status == "available"
    assert len(palette_names(manager)) == 3  # 刷新成功：全部恢复


def test_connect_failure_reports_unavailable_without_registering():
    client = FakeClient(sample_tools(), connected=False)
    manager = ActionManager()
    adapter = MCPToolAdapter("alpha", client)

    report = asyncio.run(register_server(manager, adapter))

    assert report.status == "unavailable"
    assert "connect_failed" in report.unavailable_reason
    assert manager.names() == []

    client.connected = True
    report = asyncio.run(refresh_server(manager, adapter))
    assert report.status == "available"
    assert len(report.added) == 3


def test_transport_error_marks_whole_server_unavailable():
    client = FakeClient(sample_tools())
    other = FakeClient(sample_tools())
    manager = ActionManager()
    asyncio.run(register_server(manager, MCPToolAdapter("alpha", client)))
    asyncio.run(register_server(manager, MCPToolAdapter("beta", other)))

    client.connected = False  # alpha 的进程退出
    first = asyncio.run(manager.call("alpha.search", {"query": "x"}))
    second = asyncio.run(manager.call("alpha.save", {"title": "t"}))

    assert first.meta["layer"] == "transport"
    assert second.error.startswith("tool_unavailable: transport_error")
    assert [s["status"] for s in manager.servers()] == ["unavailable", "available"]  # beta 不受影响
    assert palette_names(manager) == ["beta.search", "beta.browse", "beta.save"]


# ---------------------------------------------------------------- 可见性

def test_palette_names_filter_permissions_and_servers_before_building_views():
    manager = ActionManager()
    _register(manager, "alpha")
    _register(manager, "beta")

    allowed = {"alpha.search", "beta.save", "not_in_manager"}
    assert palette_names(manager, allowed=allowed) == ["alpha.search", "beta.save"]
    assert len(palette_names(manager, servers=["beta"])) == 3  # 按领域 / Server 路由
    assert len(palette_names(manager)) == 6


def test_palette_names_keep_local_actions_when_routing_by_server():
    manager = ActionManager()

    @manager.register
    def summarize(items: list[str]) -> dict:
        """整理摘要。"""
        return {"count": len(items)}

    _register(manager, "alpha")

    assert palette_names(manager, servers=["alpha"]) == [
        "summarize",
        "alpha.search",
        "alpha.browse",
        "alpha.save",
    ]


def test_write_names_collects_remote_writes_only():
    manager = ActionManager()

    @manager.register
    def summarize(items: list[str]) -> dict:
        """整理摘要。"""
        return {"count": len(items)}

    _register(manager, "alpha")

    assert manager.write_names() == {"alpha.save"}


# ---------------------------------------------------------------- 调用

def test_unknown_name_raises_key_error():
    manager = ActionManager()
    _register(manager, "alpha")

    with pytest.raises(KeyError):
        asyncio.run(manager.call("alpha.delete_everything", {}))


def test_remote_success_and_missing_description_issue():
    client = FakeClient(
        [{**sample_tools()[0], "description": ""}], {"search": make_result({"ok": 1})}
    )
    manager = ActionManager()

    report = asyncio.run(register_server(manager, MCPToolAdapter("alpha", client)))

    assert report.issues == ["missing_description: alpha.search"]
    observation = asyncio.run(manager.call("alpha.search", {"query": "x"}))
    assert observation.ok is True and observation.data == {"ok": 1}
    assert observation.meta["untrusted"] is True


def test_dispatcher_routes_through_manager_and_keeps_loop_action_id():
    manager = ActionManager()
    _register(manager, "alpha")

    call = ActionCall(action_id="act_1", name="alpha.search", arguments={"query": "x"}, step=1)
    observation = asyncio.run(ManagerDispatcher(manager).execute(call))

    assert observation.action_id == "act_1"  # action_id 来自循环，而不是 bridge
    assert observation.ok is True
