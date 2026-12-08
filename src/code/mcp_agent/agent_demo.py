"""09 课 E4 / E6：一个 ActionManager（本地 + 远程）接进 06 课的 ReAct 回路 + 远程写工具审批。

    python -m src.code.mcp_agent.agent_demo

三个场景：

1. 混合回路：模型先选远程读工具，再选本地 action，再选远程写工具；
2. 远程写工具审批：save_report 暂停 → checkpoint → 批准恢复 / 拒绝改方案；
3. Server 下线：远程工具调用收敛为 tool_unavailable，循环不中断。
"""

from __future__ import annotations

import asyncio
import json

from src.code.action_manager.manager import ActionManager
from src.code.research_agent.approval import ApprovalPolicy, save_checkpoint
from src.code.research_agent.contracts import ActionProposal, LoopState
from src.code.research_agent.loop import resume_loop, run_loop
from src.code.research_agent.model import ScriptedModel

from .adapter import MCPToolAdapter
from .client_demo import SERVER_FILE, make_client
from .sync import ManagerDispatcher, palette_names, register_server

# 研究 agent 的工具清单：本地两个 + 远程三个；按名称授权，权限过滤在召回之前
RESEARCH_ALLOWED = {
    "summarize",
    "format_brief",
    "technews.search_news",
    "technews.browse",
    "technews.save_report",
}


def build_manager() -> ActionManager:
    """唯一的 ActionManager：先注册本地函数，远程工具随后由 register_server 注册进来。"""
    manager = ActionManager()

    @manager.register
    def summarize(items: list[str]) -> dict:
        """把一组标题整理成一句话摘要。"""
        return {"count": len(items), "summary": "；".join(items)}

    @manager.register
    def format_brief(title: str, body: str) -> dict:
        """按固定格式输出简报文本。"""
        return {"brief": f"【{title}】{body}"}

    return manager


def palette(manager: ActionManager) -> list[str]:
    return [item["name"] for item in manager.get_infos(palette_names(manager, allowed=RESEARCH_ALLOWED))]


def show(title: str, payload) -> None:
    print(f"\n== {title} ==")
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def trace(state: LoopState) -> list[dict]:
    rows = []
    for call, observation in zip(state.actions, state.observations):
        rows.append(
            {
                "step": call.step,
                "name": call.name,
                "ok": observation.ok,
                "error": observation.error,
                "layer": observation.meta.get("layer"),
                "approval": observation.meta.get("approval"),
            }
        )
    return rows


async def scenario_hybrid(manager: ActionManager) -> None:
    """场景 1 + 2：远程读 → 本地整理 → 远程写（审批）→ 最终答案。"""
    show("研究 agent 的 palette", palette(manager))
    show("目录里的全部 action", manager.names())

    # 远程写工具自动进入审批集合：Server 没有声明 readOnlyHint=true 的都算写工具
    approval = ApprovalPolicy(required_tools=manager.write_names())
    show("需要审批的工具", sorted(approval.required_tools))

    dispatcher = ManagerDispatcher(manager)
    model = ScriptedModel(
        [
            ActionProposal(kind="action", thought="先查新闻", action="technews.search_news", arguments={"query": "openai"}),
            ActionProposal(kind="action", thought="本地整理", action="summarize", arguments={"items": ["OpenAI 发布 GPT-5.2"]}),
            ActionProposal(kind="action", thought="存档", action="technews.save_report", arguments={"title": "OpenAI 简报", "content": "GPT-5.2 发布"}),
            ActionProposal(kind="final", answer="OpenAI 发布 GPT-5.2。来源：https://example.com/openai-gpt52"),
        ]
    )

    state = await run_loop("写一份 OpenAI 简报并存档", model, dispatcher, approval=approval)
    show("遇到远程写工具：循环暂停", {"status": state.status, "pending_action": state.pending_action.name if state.pending_action else None})
    show("暂停前的轨迹", trace(state))

    checkpoint = save_checkpoint(state)  # 可以落盘，稍后恢复
    assert checkpoint["status"] == "paused"

    state = await resume_loop(state, approved=True, model=model, dispatcher=dispatcher, approval=approval)
    show("批准后恢复：循环继续到最终答案", {"status": state.status, "final_answer": state.final_answer})
    show("完整轨迹", trace(state))


async def scenario_rejected(manager: ActionManager) -> None:
    """场景 2 的拒绝分支：拒绝后生成 approval_rejected observation，模型改方案。"""
    approval = ApprovalPolicy(required_tools=manager.write_names())
    dispatcher = ManagerDispatcher(manager)
    model = ScriptedModel(
        [
            ActionProposal(kind="action", action="technews.save_report", arguments={"title": "x", "content": "y"}),
            ActionProposal(kind="action", action="technews.search_news", arguments={"query": "rust"}),
            ActionProposal(kind="final", answer="存档被拒绝，仅提供摘要。来源：https://example.com/rust-190"),
        ]
    )
    state = await run_loop("存档 Rust 简报", model, dispatcher, approval=approval)
    state = await resume_loop(state, approved=False, model=model, dispatcher=dispatcher, approval=approval)
    show("拒绝后改方案", {"status": state.status, "final_answer": state.final_answer})
    show("轨迹", trace(state))


async def scenario_server_offline(manager: ActionManager) -> None:
    """场景 3：Server 下线后，远程调用收敛为失败的 observation，循环继续。"""
    manager.mark_server_unavailable("technews", "health_check_failed")
    show("模拟 Server 下线", manager.servers())
    show("下线后的 palette", palette(manager))

    dispatcher = ManagerDispatcher(manager)
    model = ScriptedModel(
        [
            # 模型拿着旧提案仍然选了远程工具：目录不会 KeyError，而是回一个失败 observation
            ActionProposal(kind="action", action="technews.search_news", arguments={"query": "openai"}),
            ActionProposal(kind="final", answer="情报库暂不可用，本次不生成简报。"),
        ]
    )
    state = await run_loop("再写一份简报", model, dispatcher, require_citations=False)
    show("循环没有中断", {"status": state.status, "final_answer": state.final_answer})
    show("轨迹", trace(state))


async def run() -> None:
    manager = build_manager()
    async with make_client(SERVER_FILE) as client:
        await client.initialize()
        report = await register_server(manager, MCPToolAdapter("technews", client))
        show("把 technews 的工具注册进 ActionManager", report.summary())
        await scenario_hybrid(manager)
        await scenario_rejected(manager)
        await scenario_server_offline(manager)


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
