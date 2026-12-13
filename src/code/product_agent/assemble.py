"""步骤 8–9：组装与最终交付（notebook 12 §2.6–2.7）。

组装是程序的事，不是模型的事：原样保留每个局部结果、缺部分直接报错、
同样输入得到同样结构、零额外模型调用。概要 + 具体内容两层组织——
概要供 30 秒判断方向，正文供评审讨论。
"""

from __future__ import annotations

from .contracts import (
    MIN_CONTENT,
    ProductPlan,
    ProductSection,
    SECTION_KEYS,
    SECTION_TITLES,
)


class AssembleError(ValueError):
    """组装失败基类：契约不一致，拼得再整齐也是错的。"""


class MissingSectionsError(AssembleError):
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys
        super().__init__(f"缺少部分，无法组装: {keys}")


class SectionTooShortError(AssembleError):
    def __init__(self, key: str, length: int) -> None:
        self.key = key
        self.length = length
        super().__init__(f"部分过短（{length} < {MIN_CONTENT} 字）: {key}")


def assemble(
    results: dict[str, str],
    summaries: dict[str, str],
    *,
    title: str,
) -> ProductPlan:
    """把各行动项的结果按"概要 + 具体内容"拼回 ProductPlan。

    只做拼接与校验：缺部分、过短都在这里暴露（§2.4 说过——字段缺失
    的行动项最后一定在组装时暴露）。
    """
    missing = [key for key in SECTION_KEYS if not results.get(key, "").strip()]
    if missing:
        raise MissingSectionsError(missing)
    for key in SECTION_KEYS:
        content = results[key].strip()
        if len(content) < MIN_CONTENT:
            raise SectionTooShortError(key, len(content))
    sections = [
        ProductSection(
            key=key,
            title=SECTION_TITLES[key],
            summary=summaries.get(key, ""),
            content=results[key].strip(),
        )
        for key in SECTION_KEYS
    ]
    return ProductPlan(title=title, sections=sections)


def to_markdown(plan: ProductPlan) -> str:
    """步骤 9：最终交付文档——标题 + 文档摘要表 + 逐部分正文。

    结构稳定：每次都按同一顺序呈现；缺口可见：组装失败根本到不了这里。
    """
    lines: list[str] = [f"# {plan.title}", "", "## 文档摘要", "", "| 部分 | 概要 |", "| --- | --- |"]
    for section in plan.sections:
        summary = section.summary or "（无概要）"
        lines.append(f"| {section.title} | {summary} |")
    for section in plan.sections:
        lines += ["", f"## {section.title}", "", section.content]
    lines.append("")
    return "\n".join(lines)


def consistency_issues(plan: ProductPlan) -> list[str]:
    """组装后的一致性检查（§2.6 的规则版——它已经是校验，不是重新生成）。

    示例级两条机械规则，演示"程序裁决验收"的位置；更完整的做法是
    再用一次审阅请求，但同样只输出问题清单，不重写正文。
    """
    by_key = {s.key: s.content for s in plan.sections}
    issues: list[str] = []
    if "不做" not in by_key["features"]:
        issues.append("功能方案缺少 MVP 边界：没有出现“明确不做”的表述")
    if "验证" not in by_key["risks"] and "指标" not in by_key["risks"]:
        issues.append("风险与验证缺少验证方式：既没有“验证”也没有可衡量指标")
    return issues
