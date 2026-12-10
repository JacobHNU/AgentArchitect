"""11 课：ImAgent——一条飞书消息进来，一轮 turn 的全部编排。

    收到消息 → 算会话 key → 读 data/meta → 投影上下文
      → 建目录（workspace 闭包 + amap 挂载） → 收敛循环
      → 原子写回 → 卡片回显（澄清 / 最终 / 部分方案）

边界（notebook 2.2 的层表）：

- 本类不做飞书协议（gateway 做）、不做文件 IO 细节（workspace 做）、
  不做 MCP 连接（adapter/sync 做）、不决定下一步（模型做）；
- 会话隔离：key → 目录 + asyncio.Lock（同一会话串行，不同会话并行）；
- 循环结束后无论成败都原子写回——已完成的部分不丢（notebook 5.3 规则 3）。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable
from uuid import uuid4

from src.code.mcp_agent.sync import ManagerDispatcher
from src.code.research_agent.contracts import LoopState
from src.code.research_agent.model import ModelAdapter

from .contracts import SessionData, SessionMeta
from .events import EventStream, ProgressReporter, TraceSink
from .loop import ConvergenceConfig, ConvergenceLoop, TurnLoopResult
from .projection import project_context
from .tools import SessionRef, build_manager
from .workspace import TaskWorkspace, now_iso, session_key

ModelFactory = Callable[[Any, list[str], str], ModelAdapter]


class ImAgent:
    """多轮团建规划 Agent。gateway 可为真实 LarkGateway 或 fakes.FakeGateway。"""

    def __init__(
        self,
        gateway: Any,
        workspace: TaskWorkspace,
        *,
        model_factory: ModelFactory | None = None,
        config: ConvergenceConfig | None = None,
        amap_client_factory: Callable[[], Any] | None = None,
        doc_enabled: bool = False,
    ):
        self._gateway = gateway
        self._workspace = workspace
        self._model_factory = model_factory or self._default_model_factory
        self._config = config or ConvergenceConfig()
        self._amap_client_factory = amap_client_factory
        self._doc_enabled = doc_enabled
        self._locks: dict[str, asyncio.Lock] = {}
        self._amap_client: Any | None = None

    # ------------------------------------------------------------ 会话锁

    def _lock_for(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    # ------------------------------------------------------------ amap 客户端

    async def _amap_client_for(self) -> Any:
        """整个进程复用一个 amap 客户端；工具清单每轮重新登记进各自的目录。

        客户端来源优先级：注入的工厂 > .env 配置的真实 Server > 离线假高德。
        """
        if self._amap_client is None:
            if self._amap_client_factory is not None:
                factory = self._amap_client_factory
                self._amap_client = factory() if not asyncio.iscoroutinefunction(factory) else await factory()
            else:
                from .fakes import amap_fake_client
                from .tools import make_amap_client_if_configured

                self._amap_client = (
                    await make_amap_client_if_configured() or amap_fake_client()
                )
        return self._amap_client

    # ------------------------------------------------------------ 默认模型

    @staticmethod
    def _default_model_factory(manager: Any, palette: list[str], context: str) -> ModelAdapter:
        from .model import SessionModel

        return SessionModel(manager, palette, context)

    # ------------------------------------------------------------ 一轮 turn

    async def handle_message(
        self,
        tenant_id: str,
        chat_id: str,
        user_id: str,
        text: str,
        *,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        key = session_key(tenant_id, chat_id, user_id, thread_id)
        async with self._lock_for(key):
            return await self._handle_locked(key, tenant_id, chat_id, user_id, text)

    async def _handle_locked(
        self,
        key: str,
        tenant_id: str,
        chat_id: str,
        user_id: str,
        text: str,
    ) -> dict[str, Any]:
        events = EventStream()
        reporter = ProgressReporter(self._gateway, chat_id)
        events.add_sink(reporter)
        run_id = uuid4().hex
        try:
            events.add_sink(TraceSink(self._workspace.dir_for(key) / "trace.jsonl", run_id))
        except Exception:
            pass  # trace 落盘不可用时退化为纯内存事件
        events.emit("turn_started", text=text[:80])
        started = time.monotonic()

        data, meta, issues = self._workspace.load(key)
        meta.turn += 1
        meta.tenant_id, meta.chat_id, meta.user_id = tenant_id, chat_id, user_id
        data.add_user_note(text)

        ref = SessionRef(key=key, data=data)
        manager = build_manager(ref)
        amap_client = await self._amap_client_for()
        if amap_client is not None:
            from src.code.mcp_agent.adapter import MCPToolAdapter
            from src.code.mcp_agent.sync import register_server

            await register_server(manager, MCPToolAdapter("amap", amap_client, timeout=30))

        palette = manager.names(available_only=True)
        context = project_context(data, user_text=text)
        goal = (
            f"第 {meta.turn} 轮。结合已知事实处理用户消息：缺关键信息先澄清"
            f"（不重复问过的问题）；外部信息用 amap 工具查并 workspace.write 存证据；"
            f"证据足够则给可执行的两天一夜方案。"
        )

        evidence_at_start = len(data.evidence)   # 本轮新增证据的起点（harvest 配对用）
        state = LoopState(goal=goal, run_id=run_id)
        model = self._model_factory(manager, palette, context)
        loop = ConvergenceLoop(
            ManagerDispatcher(manager), self._config, events=events
        )
        try:
            result = await loop.run(
                goal, model, state=state, clarifications_used=len(data.asked_questions)
            )
        except Exception as exc:  # IM 通道不因单轮失败挂掉
            result = TurnLoopResult(
                state=LoopState(
                    goal=goal, run_id=run_id, status="failed",
                    error=f"turn_error: {type(exc).__name__}: {str(exc)[:120]}",
                )
            )

        self._apply_outcome(data, meta, result)
        self._harvest_evidence(data, result.state, evidence_at_start)
        try:
            self._respond(chat_id, data, meta, result)   # 文档链接可能写进 meta
        except Exception:
            pass  # 回显失败不丢会话事实
        self._workspace.save(key, data, meta)

        duration_ms = int((time.monotonic() - started) * 1000)
        self._write_audit(key, user_id, meta.turn, result.state.status,
                          reporter.tools_called, duration_ms, result.state.error,
                          run_id=run_id, steps=result.state.step)

        return {
            "session_key": key,
            "user_id": user_id,
            "run_id": run_id,
            "turn": meta.turn,
            "status": result.state.status,
            "clarify_question": result.clarify_question,
            "final_answer": result.state.final_answer,
            "error": result.state.error,
            "issues": issues,
            "steps": result.state.step,
            "tools_called": reporter.tools_called,
            "duration_ms": duration_ms,
        }

    def _write_audit(self, key: str, user_id: str, turn: int, status: str,
                     tools_called: list[str], duration_ms: int, error: str | None,
                     *, run_id: str, steps: int) -> None:
        """审计（P1）：谁触发、调用了什么工具、花了多久。一行一条 JSON，附在会话目录里。

        `run_id` 与会话目录 `trace.jsonl` 里的事件共用——按它可回放一次 turn 的完整链。
        """
        try:
            audit_path = self._workspace.dir_for(key) / "audit.jsonl"
            record = {
                "ts": now_iso(),
                "session_key": key,
                "run_id": run_id,
                "user_id": user_id,
                "turn": turn,
                "status": status,
                "steps": steps,
                "tools": tools_called,
                "duration_ms": duration_ms,
                "error": error,
            }
            with open(audit_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass  # 审计失败不影响主流程

    # ------------------------------------------------------------ 收尾

    @staticmethod
    def _apply_outcome(data: SessionData, meta: SessionMeta, result: TurnLoopResult) -> None:
        if result.clarify_question:
            question = result.clarify_question
            data.pending_questions = [question]
            if question not in data.asked_questions:
                data.asked_questions.append(question)
        else:
            data.pending_questions = []
        # final 且是"方案交付"（有证据支撑、回答成体系）时才更新 plan；
        # "你是谁"这类闲聊回答不动会话里的方案（避免覆盖上一版方案）
        if result.state.status == "final" and result.state.final_answer:
            if ImAgent._looks_like_deliverable(result.state.final_answer, data):
                if data.plan.status == "none":
                    data.plan.status = "final"
                data.plan.summary = result.state.final_answer[:2000]

    @staticmethod
    def _looks_like_deliverable(final_answer: str, data: SessionData) -> bool:
        return bool(data.evidence) and len(final_answer.strip()) >= 80

    @staticmethod
    def _summarize_observation(data: Any) -> str:
        """把工具结果压成一条 ≤140 字的证据摘要。"""
        import json as _json

        try:
            if isinstance(data, dict):
                if "forecasts" in data:
                    f = data["forecasts"][:2]
                    return "；".join(
                        f"{x.get('date', '')} {x.get('dayweather', '')} {x.get('daytemp', '')}~{x.get('nighttemp', '')}℃"
                        for x in f
                    )
                pois = data.get("pois")
                if pois:
                    names = [x.get("name", "") for x in pois[:3]]
                    return "候选：" + "、".join(n for n in names if n)
                route = {
                    k: data.get(k)
                    for k in ("distance_km", "duration_min", "distance", "duration")
                    if data.get(k) is not None
                }
                if route:
                    return _json.dumps(route, ensure_ascii=False)
                return _json.dumps(data, ensure_ascii=False)
        except Exception:
            pass
        return str(data)[:140]

    def _harvest_evidence(self, data: SessionData, state: LoopState,
                          evidence_at_start: int = 0) -> None:
        """兜底收割：外部工具（amap.*）的成功结果必须进 evidence——
        模型忘写时由 host 补记（验收标准 3 的确定性保证）。

        配对只在**本轮新增**的证据区间里找（防止跨轮同工具旧条目把新证据
        "抵消"掉）；`data.add_evidence` 自带 (tool, 归一化摘要) 去重兜底。
        """
        claimed: set[int] = set()
        for call, obs in zip(state.actions, state.observations):
            if not call.name.startswith("amap.") or not obs.ok:
                continue
            matched = next(
                (evidence_at_start + i for i, item in enumerate(data.evidence[evidence_at_start:])
                 if i not in claimed and item.tool == call.name),
                None,
            )
            if matched is not None:
                claimed.add(matched)
                continue
            data.add_evidence(call.name, self._summarize_observation(obs.data)[:140])

    def _respond(
        self,
        chat_id: str,
        data: SessionData,
        meta: SessionMeta,
        result: TurnLoopResult,
    ) -> None:
        if result.clarify_question:
            reporter = self._reporter_for(chat_id)
            reporter.clarify_card(result.clarify_question, data.pending_questions)
            return

        state = result.state
        if state.status == "final" and state.final_answer:
            reporter = self._reporter_for(chat_id)
            answer = state.final_answer
            # 文档只对"方案交付"轮生成；闲聊回答（如"你是谁"）不建文档
            if self._doc_enabled and self._looks_like_deliverable(answer, data):
                try:
                    _, url = self._gateway.create_document(
                        f"团建方案 · 第{meta.turn}轮", answer
                    )
                    meta.doc_url = url
                    answer = f"{answer}\n\n📄 完整文档：{url}"
                except Exception:
                    pass  # 文档失败不影响方案卡
            reporter.final_card(answer)
            return

        # 失败：用已有证据生成部分方案（notebook 6.2 兜底输出），明确标注未完成项
        partial = self._partial_plan(data, state_error=state.error or "未知")
        reporter = self._reporter_for(chat_id)
        reporter.error_card(partial)

    @staticmethod
    def _partial_plan(data: SessionData, *, state_error: str) -> str:
        """兜底输出：用已确认事实 + 证据组装部分方案，明确标注未完成项。"""
        import json as _json

        req = data.requirements
        facts = "；".join(
            f"{label}：{value}"
            for label, value in (
                ("目的地", req.destination), ("出发地", req.origin), ("日期", req.dates),
                ("人数", req.people), ("预算", req.budget),
                ("偏好", "、".join(req.preferences) if req.preferences else None),
            )
            if value not in (None, "", [])
        )
        evidence_lines = [
            f"- {item.tool}：{item.summary[:80]}" for item in data.evidence[-5:]
        ]
        missing: list[str] = []
        if data.plan.status == "none" or not data.plan.days:
            missing.append("行程编排（按天分时段）")
        if not any("weather" in item.tool for item in data.evidence):
            missing.append("天气确认")
        if not any(("direction" in item.tool or "distance" in item.tool or "transit" in item.tool)
                   for item in data.evidence):
            missing.append("交通路线测算")
        if data.plan.budget_estimate is None:
            missing.append("预算分摊估算")
        lines = [f"**部分方案（原因：{state_error[:60]}）**", ""]
        lines.append(f"**已确认需求**：{facts or '（暂无）'}")
        if evidence_lines:
            lines.append("")
            lines.append("**已查到的证据**：")
            lines.extend(evidence_lines)
        lines.append("")
        lines.append("**未完成项**：")
        lines.extend(f"- {item}" for item in missing)
        lines.append("")
        lines.append("回复\"继续\"即可接着推进；已完成的部分都在会话里。")
        return "\n".join(lines)[:2500]

    def _reporter_for(self, chat_id: str) -> ProgressReporter:
        """收尾卡片独立构造：不受循环内节流窗口影响，final/error 必达。"""
        return ProgressReporter(self._gateway, chat_id, min_interval_s=0)
