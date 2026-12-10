"""11 课：离线假件——课程与测试不需要真实飞书 / 真实高德。

- `FakeGateway`：实现 IMGateway 协议的内存版，记录发送的文本 / 卡片 / 更新，
  可编程让 update_card 抛错（测降级）；
- `amap_fake_client()`：形状与 fastmcp Client 子集一致的假高德（复用 09 的
  FakeClient），带杭州周末的罐头数据——天气 / POI / 路线。
"""

from __future__ import annotations

from typing import Any

from src.code.mcp_agent.fakes import FakeClient, make_result

AMAP_TOOLS = [
    {
        "name": "maps_weather",
        "description": "amap：查询城市天气",
        "inputSchema": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "maps_poi",
        "description": "amap：按关键词与城市搜索兴趣点",
        "inputSchema": {
            "type": "object",
            "properties": {"keywords": {"type": "string"}, "city": {"type": "string"}},
            "required": ["keywords", "city"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "maps_route",
        "description": "amap：两地点间驾车路线与耗时",
        "inputSchema": {
            "type": "object",
            "properties": {"origin": {"type": "string"}, "destination": {"type": "string"}},
            "required": ["origin", "destination"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
]

AMAP_OUTCOMES: dict[str, Any] = {
    "maps_weather": lambda args: make_result(
        {"city": args.get("city", ""), "forecast": [
            {"date": "周六", "dayweather": "小雨", "daytemp": "15", "nighttemp": "10"},
            {"date": "周日", "dayweather": "多云", "daytemp": "18", "nighttemp": "12"},
        ]},
        text="杭州周末：周六小雨10~15℃，周日多云12~18℃",
    ),
    "maps_poi": lambda args: make_result(
        {"pois": [
            {"name": "西溪湿地", "type": "公园", "indoor": False},
            {"name": "浙江省自然博物馆（安吉馆）", "type": "博物馆", "indoor": True},
            {"name": "宋城", "type": "主题乐园", "indoor": False},
        ]},
        text="候选 POI：西溪湿地 / 自然博物馆 / 宋城",
    ),
    "maps_route": lambda args: make_result(
        {"origin": args.get("origin", ""), "destination": args.get("destination", ""),
         "distance_km": 165, "duration_min": 150},
        text="上海→杭州 约165公里，驾车约2.5小时",
    ),
}


def amap_fake_client(*, connected: bool = True) -> FakeClient:
    """离线假高德：接口形状与真实 stdio Server 一致，罐头数据可预测。"""
    return FakeClient(AMAP_TOOLS, AMAP_OUTCOMES, connected=connected)


class FakeGateway:
    """内存 IM 网关：记录全部发送与更新，供断言；`fail_updates` 时模拟限流失败。"""

    def __init__(self, *, fail_updates: bool = False):
        self.sent_texts: list[tuple[str, str]] = []
        self.sent_cards: list[tuple[str, dict]] = []
        self.updates: list[tuple[str, dict]] = []
        self._next_id = 1
        self._card_ids: dict[int, str] = {}
        self.fail_updates = fail_updates
        self.degraded_texts = 0

    def send_text(self, chat_id: str, text: str) -> str:
        self.sent_texts.append((chat_id, text))
        return f"msg_{self._next_id}"

    def send_card(self, chat_id: str, card: dict) -> str:
        message_id = f"msg_{self._next_id}"
        self._next_id += 1
        self.sent_cards.append((chat_id, card))
        return message_id

    def update_card(self, message_id: str, card: dict) -> None:
        if self.fail_updates:
            raise RuntimeError("rate_limited")
        self.updates.append((message_id, card))


async def ensure_event_loop() -> None:
    """占位：FastGateway 全部为同步内存操作，无事件循环要求。"""
    return None
