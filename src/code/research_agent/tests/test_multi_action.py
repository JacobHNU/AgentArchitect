"""E8：多动作并发执行测试。"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel

from src.code.research_agent.contracts import ActionCall
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.tools import ToolRegistry, ToolResult, ToolSpec


class ProbeArgs(BaseModel):
    tag: str


class ProbeTool:
    spec = ToolSpec(
        name="probe",
        description="记录并发峰值的测试工具。",
        args_model=ProbeArgs,
        timeout_s=2.0,
    )

    def __init__(self):
        self.active = 0
        self.peak = 0

    async def run(self, tag: str) -> ToolResult:
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0.05)
        self.active -= 1
        return ToolResult(ok=True, data={"tag": tag})


def make_call(index: int) -> ActionCall:
    return ActionCall(
        action_id=f"act_{index + 1}",
        name="probe",
        arguments={"tag": str(index)},
        step=index + 1,
    )


def test_e8_execute_many_runs_concurrently():
    tool = ProbeTool()
    dispatcher = Dispatcher(ToolRegistry([tool]))
    calls = [make_call(index) for index in range(3)]

    observations = asyncio.run(dispatcher.execute_many(calls, concurrency=3))

    assert tool.peak == 3
    assert [item.data["tag"] for item in observations] == ["0", "1", "2"]


def test_e8_concurrency_one_is_sequential():
    tool = ProbeTool()
    dispatcher = Dispatcher(ToolRegistry([tool]))

    observations = asyncio.run(
        dispatcher.execute_many([make_call(0), make_call(1)], concurrency=1)
    )

    assert tool.peak == 1
    assert [item.ok for item in observations] == [True, True]


def test_e8_partial_failure_keeps_order():
    tool = ProbeTool()
    dispatcher = Dispatcher(ToolRegistry([tool]))
    calls = [
        make_call(0),
        ActionCall(action_id="act_2", name="unknown_tool", arguments={}, step=2),
        make_call(2),
    ]

    observations = asyncio.run(dispatcher.execute_many(calls, concurrency=3))

    assert observations[0].ok is True
    assert observations[1].ok is False
    assert "unknown_tool" in observations[1].error
    assert observations[2].data["tag"] == "2"
