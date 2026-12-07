"""E4：ModelRequest 生命周期测试。"""

from __future__ import annotations

import asyncio

from src.code.research_agent.contracts import ActionCall, ActionProposal, LoopState, Observation
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.loop import run_loop
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.request import (
    RequestBudget,
    RequestRunner,
    build_model_view,
)
from src.code.research_agent.tools import BoomTool, FetchPageTool, SearchNewsTool, ToolRegistry


GOAL = "调研 OpenAI 最近发布的模型"


def make_registry() -> ToolRegistry:
    return ToolRegistry([SearchNewsTool(), FetchPageTool(), BoomTool()])


def make_dispatcher() -> Dispatcher:
    return Dispatcher(make_registry())


def search() -> ActionProposal:
    return ActionProposal(
        kind="action",
        action="search_news",
        arguments={"query": "openai", "days": 7},
    )


def final() -> ActionProposal:
    return ActionProposal(
        kind="final",
        answer="OpenAI 发布 GPT-5.2。来源：https://example.com/openai-gpt52",
    )


class FlakyModel:
    """前 N 次请求模拟模型输出非法，之后按脚本返回提案。"""

    def __init__(self, failures: int, proposals: list[ActionProposal]):
        self.failures = failures
        self.proposals = proposals
        self.index = 0
        self.feedback_seen: list[str | None] = []

    async def propose(self, state: LoopState, feedback: str | None = None) -> ActionProposal:
        self.feedback_seen.append(feedback)
        if self.failures > 0:
            self.failures -= 1
            raise ValueError("缺少 kind 字段")
        proposal = self.proposals[self.index]
        self.index += 1
        return proposal


def test_e4_retries_invalid_output_then_succeeds():
    flaky = FlakyModel(failures=2, proposals=[search(), final()])
    runner = RequestRunner(flaky, make_registry(), max_retries=2)

    state = asyncio.run(run_loop(GOAL, runner, make_dispatcher()))

    assert state.status == "final"
    assert runner.stats.requests == 4  # 2 次失败 + search + final
    assert runner.stats.retries == 2
    assert flaky.feedback_seen[0] is None
    assert "缺少 kind 字段" in (flaky.feedback_seen[1] or "")
    assert flaky.feedback_seen[3] is None


def test_e4_retry_exhausted_marks_model_error():
    flaky = FlakyModel(failures=3, proposals=[])
    runner = RequestRunner(flaky, make_registry(), max_retries=1)

    state = asyncio.run(run_loop(GOAL, runner, make_dispatcher()))

    assert state.status == "failed"
    assert "model_error" in state.error
    assert "ModelRequestError" in state.error
    assert runner.stats.requests == 2
    assert runner.stats.retries == 1


def test_e4_tool_failure_is_not_retried_at_request_level():
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="boom", arguments={}),
            search(),
            final(),
        ]
    )
    runner = RequestRunner(model, make_registry())

    state = asyncio.run(run_loop(GOAL, runner, make_dispatcher()))

    assert state.status == "final"
    assert "tool_error" in state.observations[0].error
    # 工具失败只占一次模型请求，不触发请求级重试
    assert runner.stats.requests == 3
    assert runner.stats.retries == 0


def test_e4_model_call_budget_stops_run():
    runner = RequestRunner(
        ScriptedModel([search(), final()]),
        make_registry(),
        budget=RequestBudget(max_model_calls=1),
    )

    state = asyncio.run(run_loop(GOAL, runner, make_dispatcher()))

    assert state.status == "failed"
    assert "model_call_budget" in state.error
    assert runner.stats.requests == 1


def test_e4_model_view_projects_state_and_filters_tools():
    state = LoopState(goal=GOAL, max_steps=4, step=1)
    state.actions.append(
        ActionCall(action_id="act_1", name="search_news", arguments={"query": "openai"}, step=1)
    )
    state.observations.append(
        Observation(action_id="act_1", ok=True, data={"raw": "a" * 2000})
    )

    view = build_model_view(state, make_registry())

    assert view["goal"] == GOAL
    assert view["remaining_steps"] == 3
    assert [tool["name"] for tool in view["tools"]] == ["search_news", "fetch_page", "boom"]
    assert view["history"][0]["action"] == "search_news"
    assert view["history"][0]["observation"]["ok"] is True
    assert "truncated" in view["history"][0]["observation"]["data"]

    restricted = build_model_view(state, make_registry(), allowed={"search_news"})
    assert [tool["name"] for tool in restricted["tools"]] == ["search_news"]
