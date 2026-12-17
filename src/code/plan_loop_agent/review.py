"""Review generated prose against named conditions and require evidence from the prose."""

from __future__ import annotations

import json
import re
from collections import Counter
from textwrap import wrap

from pydantic import BaseModel, Field

from .requester import JsonRequester


class _Finding(BaseModel):
    criterion_id: str
    met: bool
    evidence: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    absence_checked: bool = False
    note: str = ""


class _Review(BaseModel):
    findings: list[_Finding]


_PROHIBITION = re.compile(
    r"^(?:正文|稿件|本节|全文)?\s*(?:未出现|没有|不得|不含|不出现|不列出|不写|不提及|不发布|不杜撰|禁止)"
)


def _can_verify_absence(condition: str) -> bool:
    return bool(_PROHIBITION.match(condition.strip())) and not re.search(
        r"且|并|同时|以及|[，。；,;]", condition,
    )


def review_conditions(requester: JsonRequester, content: str, conditions: list[str], *,
                      context: str = "") -> list[str]:
    """Return unsatisfied conditions, including invalid, duplicate or ungrounded findings."""
    if not conditions:
        return []
    indexed = {f"C{i}": check for i, check in enumerate(conditions, 1)}
    passages = [part for line in content.splitlines() if line.strip()
                for part in wrap(line.strip(), width=300, break_long_words=True)]
    evidence = {f"P{i}": passage for i, passage in enumerate(passages, 1)}
    output = requester.request(
        system="你负责审阅交付文档。只依据稿件中的文字判断。",
        instruct="逐条使用给定 criterion_id 审阅，每个 ID 恰好一次。"
                 "met=true 时用 evidence_ids 引用支持判定的稿件片段编号，如 [\"P3\", \"P7\"]。"
                 "直接使用这些编号，原文由程序保存。章节名或仅复述要求不足以证明通过。"
                 "如果条件只要求某内容不出现，逐段查找。确认未出现时可返回 absence_checked=true，"
                 "并在 note 说明检查的内容。含正向要求的条件仍需提供片段。"
                 "对照已确认决定，指出相互矛盾的内容。met=false 时在 note 中写明缺失内容。",
        payload=f"【验收条件】\n{json.dumps(indexed, ensure_ascii=False)}\n"
                f"【已知上下文】\n{context}\n【稿件】\n"
                + "\n".join(f"{key} {passage}" for key, passage in evidence.items()),
        spec={"findings": ([dict], "逐项 {criterion_id, met, evidence_ids(list[str]), absence_checked(bool), note}", True)},
        ensure=["findings"], out_model=_Review,
    )
    counts = Counter(item.criterion_id for item in output.findings)
    findings = {item.criterion_id: item for item in output.findings}
    failures = []
    normalized_content = " ".join(content.split())
    unexpected = set(findings) - indexed.keys()
    if unexpected:
        failures.append(f"评审返回未知条件 ID：{', '.join(sorted(unexpected))}")
    for key, condition in indexed.items():
        item = findings.get(key)
        if counts[key] != 1:
            failures.append(f"{condition}（评审缺失或重复）")
        elif item is None or not item.met:
            failures.append(f"{condition}（{item.note if item and item.note else '未满足'}）")
        elif item.evidence_ids:
            if not set(item.evidence_ids) <= evidence.keys():
                failures.append(f"{condition}（使用了不存在的正文片段）")
        elif item.absence_checked and item.note.strip() and _can_verify_absence(condition):
            continue
        elif not item.evidence.strip() or " ".join(item.evidence.split()) not in normalized_content:
            failures.append(f"{condition}（引文无法在正文中定位）")
    return failures
