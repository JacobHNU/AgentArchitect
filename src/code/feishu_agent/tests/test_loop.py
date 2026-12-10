"""11 课：收敛循环——澄清暂停、重复拒绝、工具次数上限、预算、事件序列。"""

from __future__ import annotations

import asyncio

from src.code.mcp_agent.fakes import FakeClient, make_result
from src.code.mcp_agent.sync import ManagerDispatcher, register_server
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.research_agent.contracts import ActionProposal, LoopState
from src.code.research_agent.model import ModelAdapter, ScriptedModel

from src.code.feishu_agent.events import EventStream
from src.code.feishu_agent.fakes import AMAP_TOOLS
from src.code.feishu_agent.loop import ConvergenceConfig, ConvergenceLoop


def run(coro):
    return asyncio.run(coro)


class EchoModel(ModelAdapter):
    """恒定返回同一个提案（测收敛卡死）。"""

    def __init__(self, proposal: ActionProposal):
        self.proposal_value = proposal

    async def propose(self, state, feedback=None) -> ActionProposal:
        return self.proposal_value


def build_dispatcher() -> ManagerDispatcher:
    client = FakeClient(AMAP_TOOLS, {"maps_weather": make_result({"city": "杭州"})})
    manager = __import__("src.code.action_manager.manager", fromlist=["ActionManager"]).ActionManager()
    run(register_server(manager, MCPToolAdapter("amap", client)))
    return ManagerDispatcher(manager)


def test_clarify_pauses_with_question():
    model = ScriptedModel([ActionProposal(kind="clarify", answer="预算含交通吗？")])
    result = run(ConvergenceLoop(build_dispatcher()).run("规划团建", model))
    assert result.state.status == "paused"
    assert result.clarify_question == "预算含交通吗？"


def test_repeated_action_rejected_then_final():
    repeat = ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "杭州"})
    model = ScriptedModel([
        repeat,
        repeat.model_copy(),  # 相同 (action, arguments)
        ActionProposal(kind="final", answer="只用一次天气就够了"),
    ])
    result = run(ConvergenceLoop(build_dispatcher()).run("规划", model))
    assert result.state.status == "final"
    rejections = [obs for obs in result.state.observations if not obs.ok]
    assert any("repeated_action" in (obs.error or "") for obs in rejections)
    # 只真正执行过一次
    executed = [obs for obs in result.state.observations if obs.ok]
    assert len(executed) == 1


class CyclingModel(ModelAdapter):
    """每轮换一个参数的提案（签名不同 → 不会被重复拒绝），用来测步数/预算。"""

    def __init__(self, tool: str = "amap.maps_weather"):
        self.tool = tool

    async def propose(self, state, feedback=None) -> ActionProposal:
        return ActionProposal(
            kind="action", action=self.tool, arguments={"city": f"city{state.step}"}
        )


def test_tool_attempt_limit():
    weather = ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "杭州"})
    model = ScriptedModel([
        weather,
        ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "上海"}),
        ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "广州"}),
        # 第三次提案同一工具（参数不同，签名不重复）→ 工具次数上限注入拒绝
        ActionProposal(kind="final", answer="结束"),
    ])
    events: list[str] = []

    class Sink:
        def on_event(self, event):
            events.append(event.type)

    loop = ConvergenceLoop(build_dispatcher(), ConvergenceConfig(max_tool_attempts=2))
    loop.events = EventStream()
    loop.events.add_sink(Sink())
    result = run(loop.run("规划", model))
    assert result.state.status == "final"
    assert any("tool_attempt_limit" in (obs.error or "") for obs in result.state.observations if not obs.ok)
    assert "tool_started" in events and "final_ready" in events


def test_max_steps_budget_ends_with_failure():
    loop = ConvergenceLoop(
        build_dispatcher(),
        ConvergenceConfig(max_steps=2, budget_s=30),
    )
    result = run(loop.run("规划", CyclingModel()))
    assert result.state.status == "failed"
    assert result.state.error == "max_steps"
    assert result.state.step == 2


def test_convergence_stuck_when_model_keeps_repeating():
    weather = ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "杭州"})
    loop = ConvergenceLoop(build_dispatcher(), ConvergenceConfig(max_steps=10, budget_s=30))
    result = run(loop.run("规划", EchoModel(weather)))
    # 重复提案被连续拒绝 → 收敛失败，而不是耗到步数/预算
    assert result.state.status == "failed"
    assert result.state.error == "convergence_stuck: 模型连续提出被拒绝的提案"


def test_error_event_emitted_on_budget():
    from src.code.research_agent.contracts import Observation

    class SlowDispatcher:
        async def execute(self, call):
            import time
            time.sleep(0.05)
            return Observation(action_id=call.action_id, ok=True, data={"ok": True})

    loop = ConvergenceLoop(SlowDispatcher(), ConvergenceConfig(max_steps=50, budget_s=0.05))
    result = run(loop.run("规划", CyclingModel()))
    assert result.state.error == "budget_exceeded"


def test_clarify_cap_forces_partial_answer():
    """验收标准 2：最多追问 2 轮——第 3 次 clarify 提案被注入拒绝，逼部分方案。"""
    model = ScriptedModel([
        ActionProposal(kind="clarify", answer="还差出发地？"),
        ActionProposal(kind="final", answer="部分方案：杭州两天一夜（出发地待定）"),
    ])
    loop = ConvergenceLoop(build_dispatcher())
    result = run(loop.run("规划", model, clarifications_used=2))
    assert result.state.status == "final"
    assert any("clarify_limit" in (obs.error or "") for obs in result.state.observations if not obs.ok)


def test_clarify_within_cap_still_pauses():
    model = ScriptedModel([ActionProposal(kind="clarify", answer="还差出发地？")])
    result = run(ConvergenceLoop(build_dispatcher()).run("规划", model, clarifications_used=1))
    assert result.state.status == "paused" and result.clarify_question == "还差出发地？"


def test_consecutive_failures_inject_summarize_hint():
    """§6.1 停止条件：工具连续失败超过阈值后，不再执行 action，注入总结/澄清提示。"""
    from fastmcp.exceptions import MCPError

    client = FakeClient(AMAP_TOOLS, {"maps_weather": MCPError(-32000, "amap down")})
    manager = __import__("src.code.action_manager.manager", fromlist=["ActionManager"]).ActionManager()
    run(register_server(manager, MCPToolAdapter("amap", client)))
    dispatcher = ManagerDispatcher(manager)
    model = ScriptedModel([
        ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "c1"}),
        ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "c2"}),
        ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "c3"}),
        ActionProposal(kind="action", action="amap.maps_weather", arguments={"city": "c4"}),
        ActionProposal(kind="final", answer="地图服务不可用，已跳过外部信息"),
    ])
    config = ConvergenceConfig(max_tool_attempts=5, max_consecutive_failures=3)
    result = run(ConvergenceLoop(dispatcher, config).run("规划", model))
    assert result.state.status == "final"
    failures = [obs.error or "" for obs in result.state.observations if not obs.ok]
    assert sum(1 for e in failures if e.startswith("tool_failures")) == 1  # 第 4 次提案被注入
    assert result.state.step == 3  # 只真正执行了 3 次


def test_action_validated_and_plan_updated_events():
    from src.code.action_manager.manager import ActionManager
    from src.code.feishu_agent.contracts import SessionData
    from src.code.feishu_agent.tools import SessionRef, build_manager
    from src.code.mcp_agent.sync import ManagerDispatcher as MD

    ref = SessionRef(key="k", data=SessionData())
    dispatcher = MD(build_manager(ref))
    model = ScriptedModel([
        ActionProposal(kind="action", action="workspace.write",
                       arguments={"requirements": {"destination": "杭州"}}),
        ActionProposal(kind="final", answer="ok"),
    ])
    events = []

    class Sink:
        def on_event(self, event):
            events.append(event.type)

    stream = EventStream()
    stream.add_sink(Sink())
    result = run(ConvergenceLoop(dispatcher, events=stream).run("规划", model))
    assert result.state.status == "final"
    assert "action_validated" in events
    assert "plan_updated" in events
