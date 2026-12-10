"""§6.2/§8.2：评测指标统计器（纯函数 collect 的离线测试）。"""

from __future__ import annotations

import json
from pathlib import Path

from src.code.feishu_agent.metrics import collect


def test_collect_aggregates_audit_and_trace(tmp_path: Path):
    # 两个会话：A 有 final + paused；B 只有 failed
    a = tmp_path / "feishu_A"
    b = tmp_path / "feishu_B"
    a.mkdir()
    b.mkdir()

    audits = [
        {"session_key": "A", "status": "final", "steps": 3, "duration_ms": 1000},
        {"session_key": "A", "status": "paused", "steps": 1, "duration_ms": 500},
        {"session_key": "B", "status": "failed", "steps": 8, "duration_ms": 3000},
    ]
    (a / "audit.jsonl").write_text(
        "\n".join(json.dumps(x) for x in audits[:2]), encoding="utf-8"
    )
    (b / "audit.jsonl").write_text(json.dumps(audits[2]), encoding="utf-8")

    trace_events = [
        {"type": "tool_finished", "payload": {"name": "amap.maps_weather", "ok": True}},
        {"type": "tool_finished", "payload": {"name": "amap.maps_weather", "ok": True}},
        {"type": "tool_finished", "payload": {"name": "amap.maps_geo", "ok": False}},
    ]
    (a / "trace.jsonl").write_text(
        "\n".join(json.dumps(x) for x in trace_events), encoding="utf-8"
    )

    m = collect(tmp_path)
    assert m["turns"] == 3
    assert m["final"] == 1 and m["clarify_paused"] == 1 and m["failed"] == 1
    assert m["success_rate_turn"] == round(1 / 3, 3)
    assert m["sessions"] == 2 and m["sessions_with_final"] == 1
    assert m["avg_steps"] == 4.0 and m["avg_duration_ms"] == 1500
    assert m["tool_calls"] == {"amap.maps_weather": 2, "amap.maps_geo": 1}
    assert m["tool_failures"] == {"amap.maps_geo": 1}


def test_collect_empty_root(tmp_path: Path):
    m = collect(tmp_path)
    assert m["turns"] == 0
    assert m["success_rate_turn"] is None
