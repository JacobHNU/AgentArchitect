"""Review generated prose against named conditions and require evidence from the prose.

B1（第一批）：新增结构化入口 ``review_requirements``——逐准则 ``CriterionReview``
（含被审内容指纹与 failure_kind 分类），``review_conditions`` 改为薄壳
（内部调结构化入口后折叠成原有字符串，行为逐字不变）。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from textwrap import wrap

from pydantic import BaseModel, Field

from .contracts import CriterionReview, stable_signature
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


class ReviewOutcome(BaseModel):
    """B1：一次评审的结构化结果——逐准则裁决 + 内容指纹 + 未知 ID。"""

    findings: list[CriterionReview] = Field(default_factory=list)
    content_fingerprint: str = ""
    unexpected_ids: list[str] = Field(default_factory=list)


_PROHIBITION = re.compile(
    r"^(?:正文|稿件|本节|全文)?\s*(?:未出现|没有|不得|不含|不出现|不列出|不写|不提及|不发布|不杜撰|禁止)"
)


def _can_verify_absence(condition: str) -> bool:
    return bool(_PROHIBITION.match(condition.strip())) and not re.search(
        r"且|并|同时|以及|[，。；,;]", condition,
    )


def review_requirements(requester: JsonRequester, content: str, conditions: list[str], *,
                        context: str = "") -> ReviewOutcome:
    """B1 结构化入口：逐准则裁决（请求异常照旧向上抛，由调用方按既有语义处理）。"""
    if not conditions:
        return ReviewOutcome()
    fingerprint = stable_signature(content)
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
    if isinstance(output, dict):     # 注入的假 requester 可能直接返回 dict；真实链路已校验成 _Review
        output = _Review.model_validate(output)
    counts = Counter(item.criterion_id for item in output.findings)
    findings = {item.criterion_id: item for item in output.findings}
    normalized_content = " ".join(content.split())
    unexpected = sorted(set(findings) - indexed.keys())
    structured: list[CriterionReview] = []
    for key, condition in indexed.items():
        item = findings.get(key)
        if counts[key] != 1:
            structured.append(CriterionReview(
                criterion_id=key, met=False, note=item.note if item else "",
                content_fingerprint=fingerprint, failure_kind="missing_or_duplicate"))
            continue
        if item is None or not item.met:
            structured.append(CriterionReview(
                criterion_id=key, met=False, note=item.note if item else "",
                content_fingerprint=fingerprint, failure_kind="unmet"))
            continue
        if item.evidence_ids:
            if not set(item.evidence_ids) <= evidence.keys():
                structured.append(CriterionReview(
                    criterion_id=key, met=True, evidence=item.evidence,
                    evidence_ids=list(item.evidence_ids), note=item.note,
                    content_fingerprint=fingerprint, failure_kind="invalid_evidence"))
            else:
                structured.append(CriterionReview(
                    criterion_id=key, met=True, evidence=item.evidence,
                    evidence_ids=list(item.evidence_ids), note=item.note,
                    content_fingerprint=fingerprint, failure_kind="met"))
            continue
        if item.absence_checked and item.note.strip() and _can_verify_absence(condition):
            structured.append(CriterionReview(
                criterion_id=key, met=True, evidence=item.evidence,
                absence_checked=True, note=item.note,
                content_fingerprint=fingerprint, failure_kind="absence_ok"))
            continue
        locatable = bool(item.evidence.strip()) and \
            " ".join(item.evidence.split()) in normalized_content
        structured.append(CriterionReview(
            criterion_id=key, met=True, evidence=item.evidence, note=item.note,
            content_fingerprint=fingerprint,
            failure_kind="met" if locatable else "unlocatable_quote"))
    return ReviewOutcome(findings=structured, content_fingerprint=fingerprint,
                         unexpected_ids=unexpected)


def fold_failures(outcome: ReviewOutcome, indexed: dict[str, str]) -> list[str]:
    """B1：把结构化结果折叠成 review_conditions 的历史字符串（逐字保持）。"""
    failures: list[str] = []
    if outcome.unexpected_ids:
        failures.append(f"评审返回未知条件 ID：{', '.join(sorted(outcome.unexpected_ids))}")
    by_id = {item.criterion_id: item for item in outcome.findings}
    for key, condition in indexed.items():
        item = by_id.get(key)
        kind = item.failure_kind if item is not None else "missing_or_duplicate"
        if kind == "missing_or_duplicate":
            failures.append(f"{condition}（评审缺失或重复）")
        elif kind == "unmet":
            failures.append(f"{condition}（{item.note if item and item.note else '未满足'}）")
        elif kind == "invalid_evidence":
            failures.append(f"{condition}（使用了不存在的正文片段）")
        elif kind == "unlocatable_quote":
            failures.append(f"{condition}（引文无法在正文中定位）")
    return failures


def review_conditions(requester: JsonRequester, content: str, conditions: list[str], *,
                      context: str = "") -> list[str]:
    """Return unsatisfied conditions, including invalid, duplicate or ungrounded findings.

    B1 起为薄壳：内部走 ``review_requirements``，返回值逐字等于历史行为。
    """
    if not conditions:
        return []
    outcome = review_requirements(requester, content, conditions, context=context)
    return fold_failures(outcome, {f"C{i}": check for i, check in enumerate(conditions, 1)})
