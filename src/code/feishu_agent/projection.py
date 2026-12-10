"""11 课：把 SessionData 投影成给模型看的紧凑上下文块。

不要把 data.json 原样塞进 Prompt：模型要看到的是"当前状态"，
不是历史日志。投影规则：

- 【已知事实】只列非空字段；
- 【待确认】列 pending_questions；
- 【问过的问题】列 asked_questions——模型据此不重复追问；
- 【工具证据】每条一行摘要；
- 【上一版方案】有 draft 才出现。
"""

from __future__ import annotations

from .contracts import SessionData


def project_context(data: SessionData, *, user_text: str = "") -> str:
    req = data.requirements
    lines: list[str] = ["【已知事实】"]
    facts = [
        ("目的地", req.destination),
        ("出发地", req.origin),
        ("日期", req.dates),
        ("人数", req.people),
        ("预算", req.budget),
        ("偏好", "、".join(req.preferences) if req.preferences else None),
    ]
    known = [f"{label}：{value}" for label, value in facts if value not in (None, "", [])]
    lines.extend(known if known else ["（尚无）"])

    lines.append("【待确认】")
    lines.extend(data.pending_questions or ["（无）"])

    lines.append("【问过的问题（不要重复问）】")
    lines.extend(data.asked_questions or ["（无）"])

    if data.evidence:
        lines.append("【工具证据】")
        lines.extend(f"- {item.tool}：{item.summary}" for item in data.evidence[-8:])

    if data.plan.status != "none":
        lines.append("【上一版方案】")
        summary = data.plan.summary or f"status={data.plan.status}，{len(data.plan.days)} 天"
        lines.append(summary)

    if data.user_notes:
        lines.append("【用户最近说过】")
        lines.extend(f"- {note}" for note in data.user_notes[-3:])

    if user_text:
        lines.append(f"【本轮用户消息】{user_text}")
    return "\n".join(lines)
