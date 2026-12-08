"""E4 / E6：本地 + 远程在同一个 ActionManager 里，接进 06 的 ReAct 回路；远程写工具审批。"""

from __future__ import annotations

import asyncio

from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.agent_demo import build_manager
from src.code.mcp_agent.fakes import FakeClient, make_result, sample_tools
from src.code.mcp_agent.sync import ManagerDispatcher, palette_names, register_server
from src.code.research_agent.approval import ApprovalPolicy, load_checkpoint, save_checkpoint
from src.code.research_agent.contracts import ActionProposal, Observation
from src.code.research_agent.loop import resume_loop, run_loop
from src.code.research_agent.model import ScriptedModel

NEWS = make_result({"items": [{"title": "OpenAI 发布 GPT-5.2", "url": "https://example.com/openai-gpt52"}]})


def build_manager_with_remote() -> tuple[ActionManager, FakeClient]:
    """一个 ActionManager：先注册本地函数，再把 alpha 的工具注册进来。"""
    client = FakeClient(sample_tools(), {"search": NEWS})
    manager = build_manager()
    asyncio.run(register_server(manager, MCPToolAdapter("alpha", client)))
    return manager, client


def test_scripted_model_can_pick_local_and_remote_tools():
    manager, _ = build_manager_with_remote()
    palette = manager.get_infos(
        palette_names(manager, allowed={"summarize", "format_brief", "alpha.search", "alpha.save"})
    )
    assert [view["name"] for view in palette] == [
        "summarize",
        "format_brief",
        "alpha.search",
        "alpha.save",
    ]

    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="alpha.search", arguments={"query": "openai"}),
            ActionProposal(kind="action", action="summarize", arguments={"items": ["GPT-5.2"]}),
            ActionProposal(kind="final", answer="OpenAI 发布 GPT-5.2。来源：https://example.com/openai-gpt52"),
        ]
    )
    state = asyncio.run(run_loop("写简报", model, ManagerDispatcher(manager)))

    assert state.status == "final"
    assert [call.name for call in state.actions] == ["alpha.search", "summarize"]
    assert all(isinstance(observation, Observation) for observation in state.observations)
    assert all(observation.ok for observation in state.observations)
    assert state.observations[0].action_id == "act_1"  # action_id 来自循环，而不是 bridge
    assert state.observations[0].meta["untrusted"] is True  # 远程输出带不可信标记
    assert "untrusted" not in state.observations[1].meta  # 本地输出没有


def test_remote_write_tool_pauses_resumes_and_rejects():
    manager, _ = build_manager_with_remote()
    approval = ApprovalPolicy(required_tools=manager.write_names())
    assert approval.required_tools == {"alpha.save"}

    dispatcher = ManagerDispatcher(manager)
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="alpha.save", arguments={"title": "简报"}),
            ActionProposal(kind="final", answer="已存档。"),
        ]
    )
    state = asyncio.run(run_loop("存档", model, dispatcher, approval=approval, require_citations=False))

    assert state.status == "paused"
    assert state.pending_action is not None and state.pending_action.name == "alpha.save"
    assert state.actions == []  # 暂停时没有真正调用远程工具

    restored = load_checkpoint(save_checkpoint(state))
    state = asyncio.run(
        resume_loop(
            restored, approved=True, model=model, dispatcher=dispatcher, approval=approval, require_citations=False
        )
    )

    assert state.status == "final"
    assert state.observations[0].ok is True
    assert state.observations[0].meta["approval"] == "approved"

    # 拒绝分支：approval_rejected observation 回填，模型改方案
    manager, _ = build_manager_with_remote()
    approval = ApprovalPolicy(required_tools=manager.write_names())
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="alpha.save", arguments={"title": "简报"}),
            ActionProposal(kind="final", answer="已取消存档。"),
        ]
    )
    state = asyncio.run(
        run_loop("存档", model, ManagerDispatcher(manager), approval=approval, require_citations=False)
    )
    state = asyncio.run(
        resume_loop(
            state,
            approved=False,
            model=model,
            dispatcher=ManagerDispatcher(manager),
            approval=approval,
            require_citations=False,
        )
    )

    assert state.status == "final"
    assert state.observations[0].ok is False
    assert state.observations[0].error == "approval_rejected: alpha.save"


def test_unavailable_remote_tool_becomes_failed_observation_not_crash():
    manager, client = build_manager_with_remote()
    client.connected = False
    dispatcher = ManagerDispatcher(manager)
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="alpha.search", arguments={"query": "openai"}),
            ActionProposal(kind="action", action="alpha.browse", arguments={"url": "https://example.com"}),
            ActionProposal(kind="final", answer="情报库不可用。"),
        ]
    )
    state = asyncio.run(run_loop("再查一次", model, dispatcher, require_citations=False))

    assert state.status == "final"
    assert state.observations[0].meta["layer"] == "transport"
    assert state.observations[1].error.startswith("tool_unavailable: transport_error")
    assert [s["status"] for s in manager.servers()] == ["unavailable"]
