"""11 课：卡片渲染 + 步骤流节流 + 更新失败降级。"""

from __future__ import annotations

from src.code.feishu_agent.cards import clarify_card, error_card, final_card, progress_card
from src.code.feishu_agent.events import ProgressReporter, TurnEvent
from src.code.feishu_agent.fakes import FakeGateway


def test_progress_card_has_status_progress_findings():
    card = progress_card("正在调用 amap.maps_weather", step=2,
                         tools_called=["amap.maps_weather"], findings=["周六小雨"])
    assert card["header"]["template"] == "blue"
    body = card["elements"][0]["text"]["content"]
    assert "正在调用" in body
    assert any("进行中" in e["text"]["content"] for e in card["elements"])


def test_clarify_error_final_cards_templates():
    assert clarify_card("预算含交通吗？", ["出发地"])["header"]["template"] == "orange"
    assert error_card("工具全部失败")["header"]["template"] == "red"
    assert final_card("**方案**")["header"]["template"] == "green"


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_reporter_throttles_by_interval():
    gateway = FakeGateway()
    clock = FakeClock()
    reporter = ProgressReporter(gateway, "oc_1", min_interval_s=1.5, clock=clock)
    flushes = lambda: len(gateway.sent_cards) + len(gateway.updates)

    reporter.on_event(TurnEvent(type="turn_started"))
    assert flushes() == 1                       # 首次：发一张进度卡
    assert len(gateway.updates) == 0

    clock.t = 0.5
    reporter.on_event(TurnEvent(type="tool_started", payload={"name": "amap.maps_weather"}))
    assert flushes() == 1                       # 0.5s < 1.5s：节流

    clock.t = 2.0
    reporter.on_event(TurnEvent(type="tool_started", payload={"name": "amap.maps_poi"}))
    assert flushes() == 2                       # 超过间隔：原地更新进度卡
    assert len(gateway.updates) == 1

    clock.t = 2.1
    reporter.on_event(TurnEvent(type="final_ready"))
    assert flushes() == 3                       # final 强制立即更新


def test_reporter_degrades_to_text_when_updates_fail():
    gateway = FakeGateway(fail_updates=True)
    clock = FakeClock()
    reporter = ProgressReporter(gateway, "oc_1", min_interval_s=0, clock=clock)
    reporter.on_event(TurnEvent(type="turn_started"))   # send_card 成功 → 拿到 message_id
    reporter.on_event(TurnEvent(type="error", text="工具失败"))  # update_card 失败 → 降级文本
    assert any("降级为文本" in text for _, text in gateway.sent_texts)
    # 降级后不再尝试卡片更新
    before = len(gateway.sent_texts)
    reporter.on_event(TurnEvent(type="final_ready"))
    assert len(gateway.sent_texts) == before


def test_repeated_tool_events_dedupe_tools_called():
    gateway = FakeGateway()
    reporter = ProgressReporter(gateway, "oc_1", min_interval_s=0, clock=FakeClock())
    for _ in range(3):
        reporter.on_event(TurnEvent(type="tool_started", payload={"name": "amap.maps_weather"}))
    assert reporter.tools_called == ["amap.maps_weather"]
