"""11 课：离线端到端演示——FakeGateway + 离线假高德 + 脚本化模型。

    python -m src.code.feishu_agent.demo

三轮对话走完 notebook 第二章的全部 P0 能力：

- 第 1 轮：需求写入 workspace → 缺"预算口径/出发地"→ 澄清暂停；
- 第 2 轮：用户补齐 → 查天气 / POI / 路线（假 amap）→ 证据落盘 → 生成方案；
- 第 3 轮：换个用户在同一个群提问 → 会话隔离（各自独立的 data/meta）。

会话文件落在 outputs/feishu_sessions/（git 忽略），可直接打开看 data.json / meta.json。
"""

from __future__ import annotations

import asyncio
import json

from src.code.research_agent.model import ScriptedModel

from .agent import ImAgent
from .contracts import SessionData
from .fakes import FakeGateway, amap_fake_client
from .projection import project_context
from .tools import workspace_root
from .workspace import TaskWorkspace


def _to_proposal(kind, action, arguments):
    """脚本元组约定：(kind, 工具名, 参数) / (kind, None, 文本)。"""
    from src.code.research_agent.contracts import ActionProposal

    if kind == "action":
        return ActionProposal(kind="action", action=action, arguments=arguments)
    text = arguments if isinstance(arguments, str) else action
    if kind == "clarify":
        return ActionProposal(kind="clarify", answer=text)
    return ActionProposal(kind="final", answer=text)


def scripted_factory(turn_scripts: list[list]):
    """按轮次发脚本模型：factory(manager, palette, context) 被每轮调用一次。"""
    counter = {"turn": 0}

    def factory(manager, palette, context: str):
        index = counter["turn"]
        counter["turn"] += 1
        from src.code.research_agent.model import ScriptedModel

        script = turn_scripts[min(index, len(turn_scripts) - 1)]
        return ScriptedModel([_to_proposal(*item) for item in script])

    return factory


async def run() -> None:
    gateway = FakeGateway()
    root = workspace_root()
    workspace = TaskWorkspace(root)

    # 第 1 轮：写入需求 → 澄清预算口径与出发地
    turn1 = [
        ("action", "workspace.write", {"requirements": {
            "destination": "杭州", "dates": "下月一个周末", "people": 12,
            "budget": 5000, "preferences": ["不爬山"]}}),
        ("clarify", None, "预算 5000 是总预算还是人均？是否包含交通？从哪个城市出发？"),
    ]
    # 第 2 轮：补齐 → 查天气 / POI / 路线 → 存证据 → 出方案
    turn2 = [
        ("action", "workspace.write", {"requirements": {"origin": "上海", "dates": "周六到周日"},
                                        "note_add": "总预算含交通", "pending_questions": []}),
        ("action", "amap.maps_weather", {"city": "杭州"}),
        ("action", "workspace.write", {"evidence_add": {"tool": "amap.maps_weather",
                                                         "summary": "周六小雨10~15℃，周日多云12~18℃"}}),
        ("action", "amap.maps_poi", {"keywords": "团建 景点", "city": "杭州"}),
        ("action", "workspace.write", {"evidence_add": {"tool": "amap.maps_poi",
                                                         "summary": "候选：西溪湿地（雨具）、自然博物馆（室内备选）"}}),
        ("action", "amap.maps_route", {"origin": "上海", "destination": "杭州"}),
        ("action", "workspace.write", {"evidence_add": {"tool": "amap.maps_route",
                                                         "summary": "上海→杭州165公里，驾车约2.5小时"},
                                        "plan": {"status": "draft",
                                                 "summary": "两天一夜：D1 上海→杭州，西溪湿地乘船+宋城；D2 自然博物馆（雨天备选）→返程",
                                                 "budget_estimate": 4700}}),
        ("final", None,
         "**杭州两天一夜团建方案（12 人 · 总预算 5000 · 含交通）**\n\n"
         "**D1（周六，小雨）**：上海出发驾车约 2.5 小时（165 公里）→ 西溪湿地乘船游览（备雨具）→ 晚餐后宋城夜游\n"
         "**D2（周日，多云）**：浙江省自然博物馆（室内备选，亲子友好）→ 午餐后返程\n\n"
         "**天气提示**：周六小雨 10~15℃，备雨具与外套；周日转多云。\n"
         "**预算估算**：交通约 1200 + 门票约 1800 + 餐饮约 1200 + 机动 800 ≈ 5000 元。"),
    ]

    amap = amap_fake_client()
    agent = ImAgent(
        gateway, workspace,
        model_factory=scripted_factory([turn1, turn2]),
        amap_client_factory=lambda: amap,
    )

    print("== 第 1 轮：需求不完整 → 澄清 ==")
    outcome1 = await agent.handle_message("tenant_x", "oc_chat1", "ou_organizer",
                                          "下个月找个周末，杭州周边，12 个人，预算 5000，别爬山，做个两天一夜方案")
    print(json.dumps(outcome1, ensure_ascii=False, indent=2))

    print("\n== 第 2 轮：补齐信息 → 查工具 → 出方案 ==")
    outcome2 = await agent.handle_message("tenant_x", "oc_chat1", "ou_organizer",
                                          "总预算含交通，从上海出发，周六到周日")
    print(json.dumps(outcome2, ensure_ascii=False, indent=2))

    print("\n== 第 3 轮：同群另一个用户 → 会话隔离 ==")
    outcome3 = await agent.handle_message("tenant_x", "oc_chat1", "ou_colleague", "我们也想规划团建")
    print(json.dumps({k: outcome3[k] for k in ("session_key", "turn", "status")}, ensure_ascii=False, indent=2))

    print("\n== FakeGateway 收到的卡片 ==")
    for chat_id, card in gateway.sent_cards:
        header = card["header"]["title"]["content"]
        elements = [e["text"]["content"] for e in card["elements"] if e.get("tag") == "div"]
        print(f"- [{header}] " + " | ".join(t.splitlines()[0][:60] for t in elements))

    print("\n== 会话文件 ==")
    for key in ("feishu:tenant_x:oc_chat1:ou_organizer", "feishu:tenant_x:oc_chat1:ou_colleague"):
        data_path = workspace.dir_for(key) / "data.json"
        data = SessionData.model_validate(json.loads(data_path.read_text(encoding="utf-8")))
        print(f"- {key}")
        print(f"  requirements = {data.requirements.model_dump()}")
        print(f"  evidence = {[item.tool for item in data.evidence]}")
        print(f"  asked = {data.asked_questions}")
        print(f"  投影给模型的上下文预览：\n{project_context(data)[:200]}...")


if __name__ == "__main__":
    asyncio.run(run())
