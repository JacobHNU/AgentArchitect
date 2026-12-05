"""验收规则。

目的：把结构验收与业务/证据验收分开，让编排层能区分“可重试”和“不可重试”。
功能：
- validate_structure：字段、类型、范围、枚举（pydantic）
- check_business：R1 薪资区间、R6 证据子串（不重试）
- decide_status：accepted / repaired / rejected / human_review
使用方式：
    posting, issues = validate_structure(candidate)
    issues = check_business(posting, source_text)
    status = decide_status(issues, attempts)
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from .contract import JobPosting


@dataclass
class Issue:
    rule: str
    path: str
    expected: str
    actual: str
    level: Literal["structure", "business", "evidence"]
    repairable: bool

    def __str__(self) -> str:
        return f"{self.rule} {self.path}: 期望 {self.expected}，实际 {self.actual}"


def validate_structure(data: dict | None) -> tuple[JobPosting | None, list[Issue]]:
    """只做字段、类型、范围、枚举；不判断业务矛盾。"""
    if not isinstance(data, dict):
        return None, [
            Issue("STRUCT:type", "<root>", "JSON 对象", type(data).__name__, "structure", True)
        ]
    try:
        return JobPosting.model_validate(data), []
    except ValidationError as exc:
        issues: list[Issue] = []
        for err in exc.errors():
            path = ".".join(str(part) for part in err["loc"]) or "<root>"
            issues.append(
                Issue(
                    rule=f"STRUCT:{err['type']}",
                    path=path,
                    expected=str(err.get("ctx") or err["type"]),
                    actual=str(err.get("input"))[:60],
                    level="structure",
                    repairable=True,
                )
            )
        return None, issues


def _norm(text: str) -> str:
    return "".join(text.split())


def check_business(posting: JobPosting, source_text: str) -> list[Issue]:
    """只做跨字段与证据核对；这两类失败不允许回喂重试。"""
    issues: list[Issue] = []
    salary = posting.salary

    if salary is not None:
        if salary.min is None and salary.max is None:
            issues.append(Issue("R1", "salary", "至少给出一端", "两端均为 null", "business", False))
        if (salary.min is None) != (salary.max is None):
            issues.append(
                Issue(
                    "R1",
                    "salary",
                    "单边时另一端为 null",
                    f"min={salary.min}, max={salary.max}",
                    "business",
                    False,
                )
            )
        if salary.min is not None and salary.max is not None and salary.min > salary.max:
            issues.append(
                Issue(
                    "R1",
                    "salary",
                    "min <= max",
                    f"min={salary.min}, max={salary.max}",
                    "business",
                    False,
                )
            )

        evidence = (posting.evidence.salary or "").strip()
        if not evidence:
            issues.append(
                Issue("R6", "evidence.salary", "薪资非 null 时必须给出原文片段", "空", "evidence", False)
            )
        elif _norm(evidence) not in _norm(source_text):
            issues.append(
                Issue("R6", "evidence.salary", "必须是原文子串", evidence[:60], "evidence", False)
            )

    return issues


def decide_status(issues: list[Issue], attempts: int) -> str:
    """初始三路各 1 次，合计 >3 表示至少有一组重试过。"""
    if issues:
        if all(issue.level == "evidence" for issue in issues):
            return "human_review"
        return "rejected"
    return "repaired" if attempts > 3 else "accepted"
