"""11 课：会话感知的模型适配器——实现与 06 课相同的 ModelAdapter 协议。

与 06 的 AgentlyModel 同构，但视角不同：

- 输入除了 LoopState，还有投影上下文（projection.project_context）与
  ActionManager 的 palette（name/description/parameters）；
- 输出除了 action / final，多一种 clarify（问题放 answer）；
- 模型输出非法抛 ValueError，循环转成 failed/model_error（不中断 IM 通道）。

配置沿用 .env 的 AGENT_PROVIDER → {PROVIDER}_API_KEY/_BASE_URL/_MODEL。
未配置时构造即抛错（与 06 的 LLM_CONFIG_HINT 同一口径）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from src.code.action_manager.manager import ActionManager
from src.code.research_agent.contracts import ActionProposal, LoopState
from src.code.research_agent.llm import (  # noqa: F401  复用 06 的配置加载与提示
    API_KEY,
    BASE_URL,
    LLM_AVAILABLE,
    LLM_CONFIG_HINT,
    MODEL,
    configure_agently,
)

SYSTEM_PROMPT = "你是团建规划 Agent 的决策器。你只输出 JSON，不输出 Markdown。"

INSTRUCT = """你每一轮只能做一个决定，kind 三选一：
1. 信息不足：kind="clarify"，answer 写一个具体的问题（一次只问一个，绝不重复问【问过的问题】里已有的）；
2. 还需要外部信息：kind="action"，action 必须是 palette 里的 name，arguments 符合其 parameters；
   工具返回的事实用 workspace.write 写进会话（evidence_add / requirements）；
   需要精确计算（预算分摊、日期推算、数据变换）时用 sandbox.run_python：
   代码里不能访问会话数据，结果同样用 workspace.write 存成证据；
3. 证据足够：kind="final"，answer 用中文输出可执行的团建方案
   （按天分时段、含交通建议、天气提示、预算估算），引用的数字必须来自工具证据。

硬性要求：
- 绝不编造天气 / 地点 / 路线数据；数字只能来自 observation；
- 相同的 (action, arguments) 不要重复调用，被拒绝后必须换策略；
- 预算或步数快用完时，输出"目前能确定的部分 + 还缺什么"；
- 只输出 JSON 对象，字段为 thought, kind, action, arguments, answer。"""

PROPOSAL_SPEC: dict[str, tuple[Any, str, bool]] = {
    "thought": (str, "一句话说明下一步理由，最多 240 字", False),
    "kind": (str, "只能是 action / final / clarify", True),
    "action": (str, "kind=action 时填工具名，否则空字符串", False),
    "arguments": (dict, "kind=action 时填工具参数对象，否则空对象", False),
    "answer": (str, "kind=final 填方案；kind=clarify 填问题；否则空字符串", False),
}


def normalize_proposal(data: dict[str, Any]) -> ActionProposal:
    """把宽松 JSON 收敛成应用契约；非法即抛 ValueError。"""
    if not isinstance(data, dict):
        raise ValueError(f"模型输出不是对象: {type(data).__name__}")
    kind = str(data.get("kind") or "").strip().lower()
    thought = str(data.get("thought") or "")[:240]

    if kind == "clarify":
        question = str(data.get("answer") or "").strip()
        if not question:
            raise ValueError("kind=clarify 但 answer（问题）为空")
        return ActionProposal(kind="clarify", answer=question, thought=thought)

    if kind == "final":
        answer = str(data.get("answer") or "").strip()
        if not answer:
            raise ValueError("kind=final 但 answer 为空")
        return ActionProposal(kind="final", answer=answer, thought=thought)

    if kind == "action":
        action = str(data.get("action") or "").strip()
        if not action:
            raise ValueError("kind=action 但 action 为空")
        arguments = data.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError(f"arguments 不是合法 JSON: {exc}") from exc
        if not isinstance(arguments, dict):
            raise ValueError("arguments 必须是对象")
        return ActionProposal(kind="action", action=action, arguments=arguments, thought=thought)

    raise ValueError(f"kind 非法: {kind!r}，只能是 action / final / clarify")


class SessionModel:
    """真实模型适配器：palette + 投影上下文 + 循环历史 → 一个 JSON 决定。"""

    def __init__(self, manager: ActionManager, palette_names: list[str], context_text: str):
        if not LLM_AVAILABLE:
            raise RuntimeError(LLM_CONFIG_HINT)
        configure_agently()
        self._manager = manager
        self._palette = palette_names
        self._context = context_text

    def build_payload(self, state: LoopState) -> tuple[str, str]:
        history = [
            {
                "step": call.step,
                "action": call.name,
                "arguments": call.arguments,
                "ok": obs.ok,
                "error": obs.error,
                "result": None if obs.data is None else str(obs.data)[:400],
            }
            for call, obs in zip(state.actions, state.observations)
        ]
        payload = json.dumps(
            {
                "context": self._context,
                "goal": state.goal,
                "step": state.step,
                "max_steps": state.max_steps,
                "palette": self._manager.get_infos(self._palette),
                "history": history,
            },
            ensure_ascii=False,
            default=str,
        )
        return payload, INSTRUCT

    def _request(self, payload: str, instruct: str) -> ActionProposal:
        from agently import Agently

        agent = (
            Agently.create_agent()
            .system(SYSTEM_PROMPT)
            .input(payload)
            .instruct(instruct)
            .output(PROPOSAL_SPEC, format="json")
        )
        data = agent.start(ensure_keys=["kind"], max_retries=0, raise_ensure_failure=False)
        return normalize_proposal(data)

    async def propose(self, state: LoopState, feedback: str | None = None) -> ActionProposal:
        payload, instruct = self.build_payload(state)
        if feedback:
            instruct = f"{instruct}\n\n上一次输出不可用：{feedback}\n请修正后只返回 JSON。"
        return await asyncio.to_thread(self._request, payload, instruct)
