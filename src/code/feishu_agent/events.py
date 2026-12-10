"""11 课：步骤流事件与飞书卡片的节流更新。

流式的三层里，本课明确做**步骤流 + 卡片更新**，不做 token 级流式。
设计规则（对应 notebook 5.3）：

1. 中间状态明确写"进行中"，不写"已完成"；
2. 关键证据才更新卡片，按步骤或时间间隔节流（默认 1.5s），避免触发限流；
3. `final` / `error` / `clarify` 是关键节点，强制立即更新；
4. 卡片更新失败降级为文本消息，且降级本身也要节流（每次更新至多降级一次）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

EVENT_TYPES = (
    "turn_started",
    "model_requested",
    "action_proposed",
    "action_validated",
    "tool_started",
    "tool_finished",
    "observation_added",
    "plan_updated",
    "final_ready",
    "need_clarification",
    "error",
)
FORCED_EVENTS = ("final_ready", "need_clarification", "error")
MAX_FINDINGS_ON_CARD = 6


@dataclass
class TurnEvent:
    type: str
    step: int | None = None
    text: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


class EventSink(Protocol):
    def on_event(self, event: TurnEvent) -> None: ...


class EventStream:
    """最小事件总线：多个 sink，一个事件逐个投递，sink 异常不中断流程。"""

    def __init__(self) -> None:
        self._sinks: list[EventSink] = []

    def add_sink(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    def emit(self, type: str, *, step: int | None = None, text: str = "",
             payload: dict[str, Any] | None = None) -> TurnEvent:
        if type not in EVENT_TYPES:
            raise ValueError(f"未知事件类型: {type!r}")
        event = TurnEvent(type=type, step=step, text=text, payload=payload or {})
        for sink in self._sinks:
            try:
                sink.on_event(event)
            except Exception:
                pass  # 观察者失败不影响 Agent 主流程
        return event


class TraceSink:
    """把步骤事件逐条落盘成 trace.jsonl（§8.2 可观测性：trace 维度）。

    每行：{ts, run_id, type, step, text, payload}——一次 turn 的完整事件链
    可按 run_id 回放。写文件失败不影响 Agent 主流程（EventStream 已兜底）。
    """

    def __init__(self, path, run_id: str):
        from pathlib import Path
        from .workspace import now_iso

        self._path = Path(path)
        self._run_id = run_id
        self._now_iso = now_iso
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def on_event(self, event: TurnEvent) -> None:
        record = {
            "ts": self._now_iso(),
            "run_id": self._run_id,
            "type": event.type,
            "step": event.step,
            "text": event.text[:200],
            "payload": event.payload,
        }
        with open(self._path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


class ProgressReporter:
    """把步骤事件聚合成一张飞书卡片并节流更新。

    - 每个工具事件刷新"进度"与"中间结果"两个区域；
    - 节流：距上次更新不足 min_interval_s 时跳过（final/error/clarify 强制更新）；
    - 降级：update_card 抛错 → 尝试一次 send_text 兜底，之后停止重试卡片。
    """

    def __init__(
        self,
        gateway: Any,
        chat_id: str,
        *,
        min_interval_s: float = 1.5,
        clock: Any = None,
    ):
        self._gateway = gateway
        self._chat_id = chat_id
        self._min_interval = min_interval_s
        self._clock = clock or time.monotonic
        self._last_update = float("-inf")
        self._card_message_id: str | None = None
        self._degraded = False
        self.status_text = "正在理解需求"
        self.step = 0
        self.tools_called: list[str] = []
        self.findings: list[str] = []

    # ------------------------------------------------------------ 事件入口

    def on_event(self, event: TurnEvent) -> None:
        if event.type == "turn_started":
            self.status_text = "正在理解需求"
        elif event.type == "action_proposed":
            self.status_text = f"准备调用 {event.payload.get('name', '')}"
        elif event.type == "tool_started":
            name = event.payload.get("name", "")
            self.status_text = f"正在调用 {name}"
            if name and name not in self.tools_called:
                self.tools_called.append(name)
        elif event.type == "observation_added":
            self.step = event.step or self.step
            self.status_text = "已获得结果，继续规划"
            summary = event.payload.get("summary")
            if summary:
                self.findings.append(str(summary)[:120])
        elif event.type == "plan_updated":
            self.status_text = "已把新事实写入会话"
        elif event.type == "final_ready":
            self.status_text = "方案已生成"
        elif event.type == "need_clarification":
            self.status_text = "需要你补充信息"
        elif event.type == "error":
            self.status_text = "遇到问题"
        self.maybe_flush(force=event.type in FORCED_EVENTS)

    # ------------------------------------------------------------ 卡片更新

    def maybe_flush(self, *, force: bool = False) -> None:
        now = self._clock()
        if not force and now - self._last_update < self._min_interval:
            return
        self._last_update = now
        from .cards import progress_card

        card = progress_card(
            self.status_text,
            step=self.step,
            tools_called=self.tools_called,
            findings=self.findings[-MAX_FINDINGS_ON_CARD:],
        )
        self.flush(card)

    def flush(self, card: dict) -> None:
        if self._degraded:
            return
        try:
            if self._card_message_id is None:
                self._card_message_id = self._gateway.send_card(self._chat_id, card)
            else:
                self._gateway.update_card(self._card_message_id, card)
        except Exception as exc:
            self._degraded = True
            print(f"[cards] 卡片更新失败，降级为文本：{type(exc).__name__}: {str(exc)[:200]}", flush=True)
            try:
                self._gateway.send_text(self._chat_id, f"（卡片更新失败，降级为文本）{self.status_text}")
            except Exception:
                pass  # IM 通道整体不可用时，Agent 侧只记录，不再抛出

    def final_card(self, answer_markdown: str) -> None:
        from .cards import final_card as render_final

        self.flush(render_final(answer_markdown))

    def clarify_card(self, question: str, missing: list[str]) -> None:
        from .cards import clarify_card as render_clarify

        self.flush(render_clarify(question, missing))

    def error_card(self, message: str) -> None:
        from .cards import error_card as render_error

        self.flush(render_error(message))
