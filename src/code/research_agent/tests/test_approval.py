"""E9：审批暂停、checkpoint 与恢复测试。"""

from __future__ import annotations

import asyncio
import json

from src.code.research_agent.approval import (
    ApprovalPolicy,
    load_checkpoint,
    save_checkpoint,
)
from src.code.research_agent.contracts import ActionProposal
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.loop import resume_loop, run_loop
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.tools import (
    FetchPageTool,
    SearchNewsTool,
    SendEmailTool,
    ToolRegistry,
)


GOAL = "整理并发送新闻简报"


def make_dispatcher() -> Dispatcher:
    return Dispatcher(ToolRegistry([SendEmailTool(), SearchNewsTool(), FetchPageTool()]))


def email() -> ActionProposal:
    return ActionProposal(
        kind="action",
        action="send_email",
        arguments={"to": "editor@example.com", "subject": "简报", "body": "今日要闻"},
    )


def search() -> ActionProposal:
    return ActionProposal(
        kind="action", action="search_news", arguments={"query": "openai"}
    )


def final() -> ActionProposal:
    return ActionProposal(kind="final", answer="已完成整理。来源：https://example.com/openai-gpt52")


def pause(model: ScriptedModel) -> tuple:
    policy = ApprovalPolicy(required_tools={"send_email"})
    state = asyncio.run(
        run_loop(GOAL, model, make_dispatcher(), approval=policy)
    )
    return state, policy


def test_e9_write_tool_pauses_before_execution():
    state, _ = pause(ScriptedModel([email(), search(), final()]))

    assert state.status == "paused"
    assert state.step == 0
    assert state.actions == []
    assert state.pending_action is not None
    assert state.pending_action.name == "send_email"


def test_e9_checkpoint_can_be_restored_and_approved():
    scripted = ScriptedModel([email(), search(), final()])
    paused, policy = pause(scripted)

    checkpoint = json.loads(json.dumps(save_checkpoint(paused)))
    restored = load_checkpoint(checkpoint)
    assert restored.pending_action is not None

    resumed = asyncio.run(
        resume_loop(restored, True, scripted, make_dispatcher(), approval=policy)
    )

    assert resumed.status == "final"
    assert resumed.step == 2
    assert resumed.observations[0].ok is True
    assert resumed.observations[0].meta["approval"] == "approved"


def test_e9_rejected_action_becomes_observation():
    scripted = ScriptedModel([email(), search(), final()])
    paused, policy = pause(scripted)

    resumed = asyncio.run(
        resume_loop(paused, False, scripted, make_dispatcher(), approval=policy)
    )

    assert resumed.status == "final"
    assert resumed.observations[0].ok is False
    assert "approval_rejected" in resumed.observations[0].error
    assert resumed.observations[1].ok is True


def test_e9_read_tools_do_not_pause():
    policy = ApprovalPolicy(required_tools={"send_email"})
    state = asyncio.run(
        run_loop(GOAL, ScriptedModel([search(), final()]), make_dispatcher(), approval=policy)
    )

    assert state.status == "final"
    assert state.pending_action is None
