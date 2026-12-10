"""11 课：ImAgent 端到端（离线）——三轮对话、会话隔离、证据落盘、卡片回显。"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from src.code.feishu_agent.agent import ImAgent
from src.code.feishu_agent.fakes import FakeGateway, amap_fake_client, make_result
from src.code.feishu_agent.tools import workspace_root
from src.code.feishu_agent.workspace import TaskWorkspace


def run(coro):
    return asyncio.run(coro)


def build_turn_scripts() -> list[list]:
    turn1 = [
        ("action", "workspace.write", {"requirements": {
            "destination": "杭州", "dates": "下月一个周末", "people": 12,
            "budget": 5000, "preferences": ["不爬山"]}}),
        ("clarify", None, "预算 5000 是总预算还是人均？是否包含交通？"),
    ]
    turn2 = [
        ("action", "workspace.write", {"requirements": {"origin": "上海"},
                                        "note_add": "总预算含交通", "pending_questions": []}),
        ("action", "amap.maps_weather", {"city": "杭州"}),
        ("action", "workspace.write", {"evidence_add": {"tool": "amap.maps_weather",
                                                         "summary": "周六小雨10~15℃"}}),
        ("action", "amap.maps_route", {"origin": "上海", "destination": "杭州"}),
        ("action", "workspace.write", {"evidence_add": {"tool": "amap.maps_route",
                                                         "summary": "165公里，约2.5小时"},
                                        "plan": {"status": "draft", "summary": "两天一夜：西溪湿地+博物馆",
                                                 "budget_estimate": 4700}}),
        ("final", None, "**两天一夜方案**：D1 西溪湿地（雨具）；D2 自然博物馆。预算约 4700 元。"),
    ]
    turn3 = [
        ("action", "workspace.write", {"requirements": {"destination": "上海"}}),
        ("final", None, "另一位用户的独立方案。"),
    ]
    return [turn1, turn2, turn3]


def build_agent(tmp_root: Path, *, fail_updates: bool = False):
    scripts = build_turn_scripts()
    counter = {"turn": 0}

    def factory(manager, palette, context: str):
        model = scripts[min(counter["turn"], len(scripts) - 1)]
        counter["turn"] += 1
        from src.code.research_agent.model import ScriptedModel

        return ScriptedModel([_to_proposal(*item) for item in model])

    gateway = FakeGateway(fail_updates=fail_updates)
    amap = amap_fake_client()
    workspace = TaskWorkspace(tmp_root)
    agent = ImAgent(
        gateway, workspace,
        model_factory=factory,
        amap_client_factory=lambda: amap,
    )
    return agent, gateway, amap, workspace


def _to_proposal(kind, action, arguments):
    """脚本元组约定：(kind, 工具名, 参数) / (kind, None, 文本)。"""
    from src.code.research_agent.contracts import ActionProposal

    if kind == "action":
        return ActionProposal(kind="action", action=action, arguments=arguments)
    text = arguments if isinstance(arguments, str) else action
    if kind == "clarify":
        return ActionProposal(kind="clarify", answer=text)
    return ActionProposal(kind="final", answer=text)


def test_three_turn_flow_with_isolation():
    root = Path(tempfile.mkdtemp(prefix="feishu_agent_"))
    agent, gateway, amap, workspace = build_agent(root)

    outcome1 = run(agent.handle_message("t", "oc_1", "ou_a", "杭州周边两天一夜，12人，预算5000，别爬山"))
    assert outcome1["status"] == "paused"
    assert outcome1["clarify_question"].startswith("预算")
    # 澄清问题已记录，避免重复追问
    data_path = workspace.dir_for(outcome1["session_key"]) / "data.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    assert data["asked_questions"] == ["预算 5000 是总预算还是人均？是否包含交通？"]
    assert data["requirements"]["destination"] == "杭州"

    outcome2 = run(agent.handle_message("t", "oc_1", "ou_a", "总预算含交通，从上海出发"))
    assert outcome2["status"] == "final"
    assert set(outcome2["tools_called"]) >= {"amap.maps_weather", "amap.maps_route"}
    assert amap.calls  # 假高德被真实调用过
    data2 = json.loads(data_path.read_text(encoding="utf-8"))
    assert data2["requirements"]["origin"] == "上海"
    assert data2["pending_questions"] == []            # 澄清闭环后清空
    assert len(data2["evidence"]) == 2                 # 天气 + 路线证据落盘
    assert data2["plan"]["status"] == "draft"
    # meta 轮次推进
    meta = json.loads((data_path.parent / "meta.json").read_text(encoding="utf-8"))
    assert meta["turn"] == 2

    outcome3 = run(agent.handle_message("t", "oc_1", "ou_b", "我们也想规划"))
    assert outcome3["session_key"] != outcome1["session_key"]  # 同群不同用户：会话隔离
    assert outcome3["turn"] == 1                               # 另一位用户的第 1 轮

    # 卡片回显：进度卡、澄清卡、最终卡
    templates = [card["header"]["template"] for _, card in gateway.sent_cards]
    assert "orange" in templates
    assert "green" in templates


def test_failed_turn_still_persists_and_reports_partial():
    root = Path(tempfile.mkdtemp(prefix="feishu_agent_fail_"))
    agent, gateway, _, workspace = build_agent(root)
    # 第一轮：正常写入
    outcome1 = run(agent.handle_message("t", "oc_9", "ou_a", "杭州团建"))
    assert outcome1["status"] == "paused"

    # 第二轮：注入只会读、永远不会 final 的模型 → max_steps → 部分方案
    from src.code.research_agent.contracts import ActionProposal

    class ReadForever:
        async def propose(self, state, feedback=None):
            return ActionProposal(kind="action", action="workspace.read", arguments={})

    agent._model_factory = lambda manager, palette, context: ReadForever()
    outcome2 = run(agent.handle_message("t", "oc_9", "ou_a", "继续"))
    assert outcome2["status"] == "failed"
    # 同一提案被重复注入拒绝 → 收敛卡死，而不是耗尽步数
    assert outcome2["error"].startswith("convergence_stuck")
    red_cards = [c for _, c in gateway.sent_cards if c["header"]["template"] == "red"]
    assert red_cards, "应有红色部分方案卡"
    partial_text = red_cards[-1]["elements"][0]["text"]["content"]
    assert "部分方案" in partial_text
    assert "未完成项" in partial_text
    assert "已确认需求" in partial_text  # 失败轮也要把已确认事实回给用户
    # 失败轮也持久化了事实
    data_path = workspace.dir_for(outcome2["session_key"]) / "data.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    assert data["requirements"]["destination"] == "杭州"


def test_audit_recovery_and_thread_isolation():
    """P1 审计（谁触发/调了什么/花了多久）+ 进程重启恢复 + 话题 thread 隔离。"""
    root = Path(tempfile.mkdtemp(prefix="feishu_audit_"))
    agent, gateway, amap, workspace = build_agent(root)

    o1 = run(agent.handle_message("t", "oc_5", "ou_a", "杭州团建"))
    assert o1["duration_ms"] >= 0 and o1["user_id"] == "ou_a"
    audit_path = workspace.dir_for(o1["session_key"]) / "audit.jsonl"
    records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert records[-1]["user_id"] == "ou_a"
    assert records[-1]["tools"] == ["workspace.write"]
    assert records[-1]["status"] == "paused"

    # 进程重启恢复：全新 ImAgent 实例从磁盘读到 turn=1，下一轮是 turn=2
    # （脚本模型需要显式给"续集"：真实场景由 SessionModel 按投影上下文决策）
    from src.code.research_agent.model import ScriptedModel

    agent2, g2, amap2, ws2 = build_agent(root)
    scripts = build_turn_scripts()
    agent2._model_factory = lambda manager, palette, context: ScriptedModel(
        [_to_proposal(*item) for item in scripts[1]]
    )
    o2 = run(agent2.handle_message("t", "oc_5", "ou_a", "总预算含交通，从上海出发"))
    assert o2["turn"] == 2 and o2["status"] == "final"

    # 群聊话题 thread：同一用户同群不同话题 → 会话隔离
    o3 = run(agent2.handle_message("t", "oc_5", "ou_a", "也想规划一次", thread_id="ro_9"))
    assert o3["session_key"] != o2["session_key"]
    assert o3["turn"] == 1


def test_smalltalk_final_does_not_touch_plan():
    """闲聊型 final（"你是谁"）不改写 plan、不算方案交付。"""
    from src.code.research_agent.contracts import ActionProposal
    from src.code.research_agent.model import ScriptedModel

    root = Path(tempfile.mkdtemp(prefix="feishu_chat_"))
    gateway = FakeGateway()
    workspace = TaskWorkspace(root)
    agent = ImAgent(gateway, workspace, amap_client_factory=amap_fake_client)

    model = ScriptedModel([ActionProposal(kind="final",
                                          answer="我是团建规划助手，负责依据高德地图等工具查到的真实证据为你定制方案。")])
    agent._model_factory = lambda manager, palette, context: model
    outcome = run(agent.handle_message("t", "oc_chat", "ou_x", "你是谁"))
    assert outcome["status"] == "final"

    data = json.loads((workspace.dir_for(outcome["session_key"]) / "data.json").read_text(encoding="utf-8"))
    assert data["plan"]["status"] == "none"       # 闲聊不覆盖方案
    assert data["plan"]["summary"] is None


def test_cross_turn_same_tool_evidence_not_suppressed():
    """跨轮同工具重查：新结果必须落盘（不被旧条目抵消），同结果不重复。"""
    from src.code.research_agent.contracts import ActionProposal
    from src.code.research_agent.model import ScriptedModel

    root = Path(tempfile.mkdtemp(prefix="feishu_dedup_"))
    agent, gateway, amap, workspace = build_agent(root)
    # 第一轮：查太原天气，模型自己写证据
    s1 = [
        ("action", "workspace.write", {"requirements": {"destination": "太原"}}),
        ("action", "amap.maps_weather", {"city": "太原"}),
        ("action", "workspace.write", {"evidence_add": {"tool": "amap.maps_weather",
                                                        "summary": "太原 晴 4℃/-9℃"}}),
        ("final", None, "先记下天气，方案下一轮给"),
    ]
    agent._model_factory = lambda m, p_, c: ScriptedModel([_to_proposal(*x) for x in s1])
    run(agent.handle_message("t", "oc_d", "ou_a", "太原团建"))

    # 第二轮：再查太原天气（结果变化），模型忘写证据 → harvest 兜底
    amap.outcomes["maps_weather"] = make_result({"city": "太原", "forecast": "雨夹雪 -2~3℃"})
    s2 = [
        ("action", "amap.maps_weather", {"city": "太原"}),
        ("final", None, "天气有变，方案待定"),
    ]
    agent._model_factory = lambda m, p_, c: ScriptedModel([_to_proposal(*x) for x in s2])
    outcome2 = run(agent.handle_message("t", "oc_d", "ou_a", "天气如何"))

    data = json.loads((workspace.dir_for(outcome2["session_key"]) / "data.json").read_text(encoding="utf-8"))
    weather = [e for e in data["evidence"] if e["tool"] == "amap.maps_weather"]
    assert len(weather) == 2, f"新一轮天气证据应落盘（旧条目不应抵消新证据）: {weather}"
    assert weather[0]["summary"] != weather[1]["summary"]  # 新旧结果各自保留


def test_trace_and_audit_run_id():
    """§8.2 可观测性：trace.jsonl 事件链 + audit 携带 run_id/steps。"""
    root = Path(tempfile.mkdtemp(prefix="feishu_trace_"))
    agent, gateway, amap, workspace = build_agent(root)
    o = run(agent.handle_message("t", "oc_t", "ou_a", "杭州团建"))

    trace_path = workspace.dir_for(o["session_key"]) / "trace.jsonl"
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    types = [e["type"] for e in events]
    assert types[0] == "turn_started" and types[-1] == "need_clarification"
    assert "tool_started" in types and "tool_finished" in types
    run_ids = {e["run_id"] for e in events}
    assert run_ids == {o["run_id"]}                      # 一次 turn 一条事件链
    finished = [e for e in events if e["type"] == "tool_finished"]
    assert any("duration_ms" in e["payload"] for e in finished)  # 工具级耗时

    audit = [json.loads(l) for l in (workspace.dir_for(o["session_key"]) / "audit.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert audit[-1]["run_id"] == o["run_id"]
    assert isinstance(audit[-1]["steps"], int)
