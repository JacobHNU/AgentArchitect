"""真实 LLM 适配：Agently OpenAICompatible + 应用级 ActionProposal 输出。

与 `ScriptedModel` 实现同一个 `ModelAdapter.propose` 协议：

- 模型只负责生成 `ActionProposal`（kind/action/arguments/answer/thought）；
- 工具仍由应用自己的 `Dispatcher` 执行；
- 模型输出非法时抛 `ValueError`，交给 `RequestRunner` 做请求级重试。

配置读取 `.env` 中的统一入口：

    AGENT_PROVIDER=openai
    OPENAI_API_KEY=...
    OPENAI_BASE_URL=...
    OPENAI_MODEL=...
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from agently import Agently
from dotenv import load_dotenv

from .contracts import ActionProposal, LoopState
from .request import build_model_view
from .tools import ToolRegistry

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _find_env() -> Path:
    for base in (Path.cwd(), *Path.cwd().parents):
        candidate = base / ".env"
        if candidate.exists():
            return candidate
    return PROJECT_ROOT / ".env"


load_dotenv(_find_env(), override=True)

PROVIDER = os.getenv("AGENT_PROVIDER", "openai").strip().lower()
API_KEY = os.getenv(f"{PROVIDER.upper()}_API_KEY", "").strip()
BASE_URL = (
    os.getenv("AGENT_BASE_URL") or os.getenv(f"{PROVIDER.upper()}_BASE_URL") or ""
).strip() or None
MODEL = (os.getenv("AGENT_MODEL") or os.getenv(f"{PROVIDER.upper()}_MODEL") or "").strip()
LLM_AVAILABLE = bool(API_KEY and MODEL)
LLM_CONFIG_HINT = (
    "未配置真实模型：请在 .env 设置 AGENT_PROVIDER 对应变量，"
    "例如 OPENAI_API_KEY / OPENAI_BASE_URL / OPENAI_MODEL"
)

SYSTEM_PROMPT = "你是研究 Agent 的规划器。你只输出 JSON，不输出 Markdown。"

INSTRUCT = """
你每一轮只能做一个决定：
1. 还需要信息：kind="action"，action 必须是 tools 里的 name，arguments 必须符合该工具的 parameters；
2. 证据足够：kind="final"，用中文回答目标，answer 中引用的每个链接都必须逐字来自 history 中 observation.data 里出现过的 url。

硬性要求：
- 不要编造 URL；最终答案里的链接只能来自 observation；
- 不要重复执行 history 中已经成功的相同 (action, arguments)；
- 工具失败时换工具或换参数，不要原样重试；
- remaining_steps 为 0 时必须给 final 或明确说明无法完成；
- thought 用一句话说明理由，不超过 240 字；
- 只输出 JSON 对象，字段为 thought, kind, action, arguments, answer。
""".strip()

PROPOSAL_SPEC: dict[str, tuple[Any, str, bool]] = {
    "thought": (str, "一句话说明下一步理由，最多 240 字", False),
    "kind": (str, "只能是 action 或 final", True),
    "action": (str, "kind=action 时填工具名，否则空字符串", False),
    "arguments": (dict, "kind=action 时填工具参数对象，否则空对象", False),
    "answer": (str, "kind=final 时填最终答案，否则空字符串", False),
}


def configure_agently() -> None:
    if not LLM_AVAILABLE:
        raise RuntimeError(
            "未配置真实模型：请在 .env 设置 OPENAI_API_KEY 与 OPENAI_MODEL（或对应 provider 变量）"
        )
    Agently.set_settings(
        "OpenAICompatible",
        {"base_url": BASE_URL, "api_key": API_KEY, "model": MODEL},
    )


def normalize_proposal(data: dict[str, Any]) -> ActionProposal:
    """把模型返回的宽松 JSON 收敛成应用契约。

    模型可能把 arguments 写成 JSON 字符串，也可能把无关字段留空；
    这里统一校验并抛出 ValueError，让上层去重试。
    """
    if not isinstance(data, dict):
        raise ValueError(f"模型输出不是对象: {type(data).__name__}")

    kind = str(data.get("kind") or "").strip().lower()
    thought = str(data.get("thought") or "")[:240]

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
        return ActionProposal(
            kind="action", action=action, arguments=arguments, thought=thought
        )

    raise ValueError(f"kind 非法: {kind!r}，只能是 action 或 final")


class AgentlyModel:
    """真实模型适配器，实现 `ModelAdapter.propose`。"""

    def __init__(
        self,
        registry: ToolRegistry,
        allowed: set[str] | None = None,
    ):
        if LLM_AVAILABLE:
            configure_agently()
        self.registry = registry
        self.allowed = allowed

    def build_payload(self, state: LoopState, feedback: str | None = None) -> tuple[str, str]:
        view = build_model_view(state, self.registry, allowed=self.allowed)
        payload = json.dumps(view, ensure_ascii=False, default=str)
        instruct = INSTRUCT
        if feedback:
            instruct = f"{INSTRUCT}\n\n上一次输出不可用：{feedback}\n请修正后只返回 JSON。"
        return payload, instruct

    def _request(self, payload: str, instruct: str) -> ActionProposal:
        agent = (
            Agently.create_agent()
            .system(SYSTEM_PROMPT)
            .input(payload)
            .instruct(instruct)
            .output(PROPOSAL_SPEC, format="json")
        )
        data = agent.start(
            ensure_keys=["kind"],
            max_retries=0,
            raise_ensure_failure=False,
        )
        return normalize_proposal(data)

    async def propose(
        self,
        state: LoopState,
        feedback: str | None = None,
    ) -> ActionProposal:
        if not LLM_AVAILABLE:
            raise RuntimeError("未配置真实模型，无法调用 AgentlyModel")
        payload, instruct = self.build_payload(state, feedback)
        return await asyncio.to_thread(self._request, payload, instruct)
