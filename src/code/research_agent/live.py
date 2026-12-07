"""真实 LLM + 真实工具运行入口。

用法：
    python -m src.code.research_agent.live --goal "调研 OpenAI 最近发布的模型"
    python -m src.code.research_agent.live --goal "..." --max-steps 4 --no-citations
"""

from __future__ import annotations

import argparse
import asyncio
import json

from .dispatcher import Dispatcher
from .llm import LLM_AVAILABLE, LLM_CONFIG_HINT, MODEL, AgentlyModel
from .live_tools import LiveFetchPageTool, LiveSearchNewsTool
from .loop import run_loop
from .request import RequestBudget, RequestRunner
from .tools import ToolRegistry


def build_runtime(max_model_calls: int = 18) -> tuple[Dispatcher, RequestRunner]:
    registry = ToolRegistry([LiveSearchNewsTool(), LiveFetchPageTool()])
    dispatcher = Dispatcher(registry)
    model = AgentlyModel(registry, allowed={"search_news", "fetch_page"})
    runner = RequestRunner(
        model,
        registry,
        budget=RequestBudget(
            max_model_calls=max_model_calls,
            max_input_chars=16000,
            max_output_chars=4000,
        ),
    )
    return dispatcher, runner


async def run(goal: str, max_steps: int = 6, require_citations: bool = True):
    dispatcher, runner = build_runtime(max_model_calls=max_steps * 3 + 3)
    state = await run_loop(
        goal,
        runner,
        dispatcher,
        max_steps=max_steps,
        require_citations=require_citations,
    )
    return state, runner


def _clip(value, limit: int = 240) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + " ..."


def main() -> None:
    parser = argparse.ArgumentParser(description="真实 LLM + 真实工具的 ReAct 回路")
    parser.add_argument("--goal", default="调研 OpenAI 最近发布的模型")
    parser.add_argument("--max-steps", type=int, default=6)
    parser.add_argument(
        "--no-citations",
        action="store_true",
        help="不要求最终答案的链接来自 observation（调试用）",
    )
    args = parser.parse_args()

    if not LLM_AVAILABLE:
        print(LLM_CONFIG_HINT)
        raise SystemExit(2)

    print(f"model: {MODEL}")
    print(f"goal: {args.goal}")
    state, runner = asyncio.run(
        run(args.goal, max_steps=args.max_steps, require_citations=not args.no_citations)
    )

    print(f"\nstatus: {state.status}")
    print(f"error: {state.error}")
    print(f"steps: {state.step}")
    for action, observation in zip(state.actions, state.observations):
        print(f"- {action.action_id} {action.name}({_clip(action.arguments)}) ok={observation.ok}")
        if observation.ok:
            print(f"    data: {_clip(observation.data)}")
        else:
            print(f"    error: {observation.error}")

    print(f"\nfinal: {state.final_answer}")
    print(
        f"\nmodel requests: {runner.stats.requests}  "
        f"request retries: {runner.stats.retries}"
    )
    if runner.stats.last_error:
        print(f"last model error: {runner.stats.last_error}")


if __name__ == "__main__":
    main()
