"""流程辅助函数。

目的：把与编排框架无关的切分、合并、字段归组和结果组装集中在一处。
功能：
- split_text：按字段语义给出三组任务文本（允许重叠）
- merge_partials：把三组局部结果拼成 JobPosting 候选对象
- group_for_path：结构错误字段路径 → 责任字段组
- result_payload：统一交付结构
使用方式：
    from src.code.shared.flow_utils import split_text, merge_partials, group_for_path
"""

from dataclasses import asdict
from typing import Any

from .contract import JobPosting
from .validation import Issue

SALARY_KEYS = ("薪", "工资", "待遇", "面议", "K", "万", "元")
REQUIREMENT_KEYS = (
    "学历",
    "本科",
    "硕士",
    "博士",
    "经验",
    "技能",
    "熟悉",
    "掌握",
    "了解",
    "要求",
    "远程",
    "办公",
    "截止",
    "专业",
)

BASIC_FIELDS = {"job_title", "company", "city", "raw_city", "employment_type"}
REQUIREMENT_FIELDS = {
    "experience_min_years",
    "education",
    "skills",
    "remote_policy",
    "expires_at",
}


def split_text(text: str) -> dict[str, str]:
    """按字段语义切分，允许一行同时进入多个组；空组回退到全文。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    groups: dict[str, list[str]] = {"basic": [], "salary": [], "requirements": []}

    for line in lines:
        is_salary = any(key in line for key in SALARY_KEYS)
        is_requirement = any(key in line for key in REQUIREMENT_KEYS)
        if is_salary:
            groups["salary"].append(line)
        if is_requirement:
            groups["requirements"].append(line)
        if not is_salary and not is_requirement:
            groups["basic"].append(line)

    return {name: "\n".join(content) or text for name, content in groups.items()}


def merge_partials(
    basic: dict | None,
    salary: dict | None,
    requirements: dict | None,
) -> dict:
    """合并三份局部结果；缺组时不补默认值，让结构验收暴露问题。"""
    candidate: dict[str, Any] = {}
    if basic:
        candidate.update(basic)
    if salary:
        candidate["salary"] = salary.get("salary")
        candidate["evidence"] = salary.get("evidence")
    if requirements:
        candidate.update(requirements)
    return candidate


def group_for_path(path: str) -> str | None:
    """把结构错误路径映射到字段组，用于只重试对应组。"""
    if not path:
        return None
    if path.startswith("salary") or path.startswith("evidence"):
        return "salary"
    root = path.split(".", 1)[0]
    if root in BASIC_FIELDS:
        return "basic"
    if root in REQUIREMENT_FIELDS:
        return "requirements"
    return None


def issues_to_dict(issues: list[Issue]) -> list[dict]:
    return [asdict(issue) for issue in issues]


def result_payload(
    *,
    status: str,
    posting: JobPosting | None,
    structure_issues: list[Issue] | list[dict],
    business_issues: list[Issue] | list[dict],
    attempts: dict[str, int],
    raw: dict[str, str],
) -> dict:
    def normalize(items):
        return [asdict(item) if isinstance(item, Issue) else item for item in items]

    return {
        "status": status,
        "posting": posting.model_dump(mode="json") if posting is not None else None,
        "structure_issues": normalize(structure_issues),
        "business_issues": normalize(business_issues),
        "attempts": attempts,
        "raw": raw,
    }
