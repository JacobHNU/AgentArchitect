"""07：ActionManager 注册、读取、调用测试。"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from src.code.action_manager.manager import ActionManager


def make_manager() -> tuple[ActionManager, object]:
    manager = ActionManager()

    @manager.register
    def search(query: str, days: int = 7) -> dict:
        """搜索最近 N 天的科技新闻。"""
        return {"query": query, "days": days}

    return manager, search


def test_action_spec_has_four_fields():
    manager, search = make_manager()
    spec = manager.get("search")

    assert spec.name == "search"
    assert spec.description == "搜索最近 N 天的科技新闻。"
    assert spec.func is search
    assert spec.parameters["properties"]["query"]
    assert spec.parameters["required"] == ["query"]


def test_register_uses_function_name_and_docstring():
    manager, _ = make_manager()
    spec = manager.get("search")

    assert spec.name == "search"
    assert "科技新闻" in spec.description


def test_register_supports_explicit_overrides():
    manager = ActionManager()

    def search(query: str) -> dict:
        """默认描述。"""
        return {"query": query}

    manager.register(search, name="web_search", description="显式描述")
    spec = manager.get("web_search")

    assert spec.name == "web_search"
    assert spec.description == "显式描述"


def test_decorator_returns_original_function():
    manager, search = make_manager()

    assert search("openai", 3) == {"query": "openai", "days": 3}
    assert "search" in manager.names()


def test_missing_description_is_rejected():
    manager = ActionManager()

    def no_doc(query: str) -> dict:
        return {"query": query}

    with pytest.raises(ValueError):
        manager.register(no_doc)


def test_duplicate_registration_is_rejected():
    manager, search = make_manager()

    with pytest.raises(ValueError):
        manager.register(search, name="search", description="重复注册")


def test_explicit_args_must_match_function_parameters():
    manager = ActionManager()

    class WrongArgs(BaseModel):
        other: str

    def fetch(url: str) -> dict:
        """读取网页。"""
        return {"url": url}

    with pytest.raises(ValueError):
        manager.register(fetch, name="fetch", description="读取网页", args=WrongArgs)


def test_get_infos_returns_model_view_without_func():
    manager, _ = make_manager()
    infos = manager.get_infos("search")

    assert len(infos) == 1
    assert set(infos[0]) == {"name", "description", "parameters"}
    assert "func" not in infos[0]


def test_get_infos_group_keeps_requested_order():
    manager, _ = make_manager()

    @manager.register
    def browse(url: str) -> dict:
        """读取网页正文。"""
        return {"url": url}

    infos = manager.get_infos(["browse", "search"])
    assert [info["name"] for info in infos] == ["browse", "search"]


def test_get_infos_unknown_action_raises():
    manager, _ = make_manager()
    with pytest.raises(KeyError):
        manager.get_infos(["search", "not_registered"])


def test_agent_only_stores_names():
    manager, _ = make_manager()

    @manager.register
    def browse(url: str) -> dict:
        """读取网页正文。"""
        return {"url": url}

    research_names = ["search"]

    assert len(manager) == 2
    assert [info["name"] for info in manager.get_infos(research_names)] == research_names


def test_dynamic_loading_uses_runtime_name_lists():
    manager, _ = make_manager()

    @manager.register
    def browse(url: str) -> dict:
        """读取网页正文。"""
        return {"url": url}

    @manager.register
    def summarize(items: list[str]) -> dict:
        """把资料整理成简报。"""
        return {"count": len(items)}

    research = [info["name"] for info in manager.get_infos(["search", "browse"])]
    writer = [info["name"] for info in manager.get_infos(["browse", "summarize"])]
    workflow_step = [info["name"] for info in manager.get_infos(["browse"])]

    assert research == ["search", "browse"]
    assert writer == ["browse", "summarize"]
    assert workflow_step == ["browse"]
    # 名称清单是运行时参数，不是注册表状态
    assert manager.names() == ["search", "browse", "summarize"]


def test_get_unknown_action_raises():
    manager, _ = make_manager()
    with pytest.raises(KeyError):
        manager.get("not_registered")


def test_call_success_returns_observation():
    manager, _ = make_manager()
    observation = asyncio.run(manager.call("search", {"query": "openai"}))

    assert observation.ok is True
    assert observation.data == {"query": "openai", "days": 7}
    assert observation.meta["action"] == "search"


def test_call_missing_arguments_raises():
    manager, _ = make_manager()

    with pytest.raises(TypeError):
        asyncio.run(manager.call("search", {"days": 3}))


def test_call_unknown_action_raises():
    manager, _ = make_manager()

    with pytest.raises(KeyError):
        asyncio.run(manager.call("delete_database", {}))


def test_call_action_error_becomes_observation():
    manager = ActionManager()

    @manager.register
    def boom() -> None:
        """故意失败。"""
        raise RuntimeError("boom")

    observation = asyncio.run(manager.call("boom", {}))
    assert observation.ok is False
    assert "action_error: RuntimeError: boom" in observation.error


def test_async_function_is_supported():
    manager = ActionManager()

    @manager.register
    async def fetch_page(url: str) -> dict:
        """异步读取网页。"""
        return {"url": url}

    observation = asyncio.run(manager.call("fetch_page", {"url": "https://example.com"}))
    assert observation.ok is True
    assert observation.data == {"url": "https://example.com"}


def test_call_extra_arguments_raises():
    manager, _ = make_manager()

    with pytest.raises(TypeError):
        asyncio.run(manager.call("search", {"query": "openai", "unknown": 1}))
