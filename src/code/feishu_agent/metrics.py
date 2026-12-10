"""第 11 课 §6.2 / §8.2：评测指标统计器（可观测性·指标维度）。

    python -m src.code.feishu_agent.metrics [会话根目录]

读取会话根目录下所有 `audit.jsonl`（turn 级）与 `trace.jsonl`（工具级），
输出 notebook §6.2 评测指标表：

- 成功率（轮级 final 占比；会话级"有 final 的会话"占比）
- 平均步数 / 平均耗时
- 澄清轮数（paused）
- 各工具调用次数与失败次数（来自 trace.jsonl 的 tool_finished）

原始数据不删不改；统计失败（缺文件 / 坏行）按缺失处理。
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def _iter_jsonl(path: Path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        if not line.strip():
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def collect(root: Path) -> dict:
    """聚合所有会话的 audit / trace，返回指标字典（纯函数，供测试）。"""
    root = Path(root)
    turns: list[dict] = []
    tool_calls: Counter = Counter()
    tool_failures: Counter = Counter()

    for audit_file in root.glob("*/audit.jsonl"):
        for record in _iter_jsonl(audit_file):
            turns.append(record)
    for trace_file in root.glob("*/trace.jsonl"):
        for record in _iter_jsonl(trace_file):
            if record.get("type") != "tool_finished":
                continue
            name = (record.get("payload") or {}).get("name", "?")
            tool_calls[name] += 1
            if not (record.get("payload") or {}).get("ok", True):
                tool_failures[name] += 1

    total = len(turns)
    final = sum(1 for t in turns if t.get("status") == "final")
    paused = sum(1 for t in turns if t.get("status") == "paused")
    failed = total - final - paused
    durations = [t["duration_ms"] for t in turns if isinstance(t.get("duration_ms"), (int, float))]
    steps = [t["steps"] for t in turns if isinstance(t.get("steps"), (int, float))]
    sessions = {t.get("session_key") for t in turns}
    sessions_ok = {t.get("session_key") for t in turns if t.get("status") == "final"}

    return {
        "sessions": len(sessions),
        "sessions_with_final": len(sessions_ok),
        "turns": total,
        "final": final,
        "clarify_paused": paused,
        "failed": failed,
        "success_rate_turn": round(final / total, 3) if total else None,
        "success_rate_session": round(len(sessions_ok) / len(sessions), 3) if sessions else None,
        "avg_steps": round(sum(steps) / len(steps), 2) if steps else None,
        "avg_duration_ms": round(sum(durations) / len(durations)) if durations else None,
        "tool_calls": dict(tool_calls),
        "tool_failures": dict(tool_failures),
    }


def main() -> None:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else _default_root()
    metrics = collect(root)
    print(f"会话根目录：{root}")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


def _default_root() -> Path:
    from .tools import workspace_root

    return workspace_root()


if __name__ == "__main__":
    main()
