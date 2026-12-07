"""运行 06 课演示：E1 显式 while、E2 TriggerFlow、E4 请求生命周期、E7 工具发现、E9 审批。"""

from __future__ import annotations

import asyncio

from .approval import ApprovalPolicy
from .contracts import ActionProposal, LoopState
from .dispatcher import Dispatcher
from .flow import run_flow
from .loop import resume_loop, run_loop
from .model import ScriptedModel
from .request import RequestRunner
from .resolver import ToolResolver
from .tools import (
    BoomTool,
    FetchPageTool,
    SearchArxivTool,
    SearchGithubTool,
    SearchNewsTool,
    SendEmailTool,
    ToolRegistry,
)


GOAL = "调研 OpenAI 最近发布的模型"


def make_registry() -> ToolRegistry:
    return ToolRegistry([SearchNewsTool(), FetchPageTool(), BoomTool()])


def make_dispatcher() -> Dispatcher:
    return Dispatcher(make_registry())


def proposals() -> list[ActionProposal]:
    return [
        ActionProposal(
            thought="先搜索候选",
            kind="action",
            action="search_news",
            arguments={"query": "openai", "days": 7},
        ),
        ActionProposal(
            thought="读最相关的一页",
            kind="action",
            action="fetch_page",
            arguments={"url": "https://example.com/openai-gpt52"},
        ),
        ActionProposal(
            thought="证据已足够",
            kind="final",
            answer="OpenAI 发布 GPT-5.2，推理和工具调用能力提升。来源：https://example.com/openai-gpt52",
        ),
    ]


def show(title: str, state: LoopState) -> None:
    print(f"\n== {title} ==")
    print(f"status: {state.status}")
    print(f"error: {state.error}")
    print(f"steps: {state.step}")
    for action, observation in zip(state.actions, state.observations):
        print(
            f"- {action.action_id} {action.name}({action.arguments}) "
            f"ok={observation.ok} error={observation.error}"
        )
    print(f"final: {state.final_answer}")


async def demo_e7() -> None:
    specs = [
        SearchNewsTool().spec,
        FetchPageTool().spec,
        SearchArxivTool().spec,
        SearchGithubTool().spec,
        SendEmailTool().spec,
    ]
    palette = ToolResolver(specs).resolve("论文 paper", top_k=2)
    print("\n== E7 ToolResolver ==")
    print("query=论文 paper -> " + ", ".join(palette.names))


async def demo_e9() -> None:
    approval = ApprovalPolicy(required_tools={"send_email"})
    model = ScriptedModel(
        [
            ActionProposal(
                thought="把简报发出去",
                kind="action",
                action="send_email",
                arguments={
                    "to": "editor@example.com",
                    "subject": "简报",
                    "body": "今日要闻",
                },
            ),
            ActionProposal(kind="final", answer="已取消发送，保留草稿。"),
        ]
    )
    dispatcher = Dispatcher(ToolRegistry([SendEmailTool()]))

    paused = await run_loop(
        "发送简报", model, dispatcher, approval=approval, require_citations=False
    )
    print("\n== E9 审批 ==")
    print(f"paused: status={paused.status} pending={paused.pending_action.name}")

    resumed = await resume_loop(
        paused, False, model, dispatcher, approval=approval, require_citations=False
    )
    print(
        f"resumed: status={resumed.status} "
        f"observation={resumed.observations[0].error}"
    )


async def main() -> None:
    # E1：显式 while 循环
    e1 = await run_loop(GOAL, ScriptedModel(proposals()), make_dispatcher())
    show("E1 显式 while", e1)

    # E2：TriggerFlow 保存状态、事件与回边
    e2, events = await run_flow(GOAL, ScriptedModel(proposals()), make_dispatcher())
    show("E2 TriggerFlow", e2)
    print("events: " + " -> ".join(event.name for event in events))
    print(
        "E1/E2 一致: "
        f"{e1.status == e2.status and e1.step == e2.step and e1.final_answer == e2.final_answer}"
    )

    # E4：请求级重试与预算统计
    runner = RequestRunner(ScriptedModel(proposals()), make_registry())
    e4 = await run_loop(GOAL, runner, make_dispatcher())
    print("\n== E4 ModelRequest ==")
    print(f"status: {e4.status}")
    print(f"model requests: {runner.stats.requests}")
    print(f"request retries: {runner.stats.retries}")

    await demo_e7()
    await demo_e9()


if __name__ == "__main__":
    asyncio.run(main())
