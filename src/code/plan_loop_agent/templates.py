"""The shared chapter contract for planning, execution and assembly."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from graphlib import CycleError, TopologicalSorter
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.code.product_agent.contracts import SECTION_KEYS, SECTION_TITLES


class SectionSpec(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    title: str = Field(min_length=1)
    purpose: str = ""
    required: bool = True
    minimum_done_when: tuple[str, ...] = ()
    target_done_when: tuple[str, ...] = ()
    min_chars: int | None = Field(default=None, ge=1)
    max_chars: int | None = Field(default=None, ge=1)
    depends_on: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_section(self) -> SectionSpec:
        if self.min_chars and self.max_chars and self.min_chars > self.max_chars:
            raise ValueError(f"{self.key} 的最小字数超过最大字数")
        criteria = self.minimum_done_when + self.target_done_when
        if any(not item.strip() for item in criteria) or len(set(criteria)) != len(criteria):
            raise ValueError(f"{self.key} 的验收条目须非空且唯一")
        return self


class DocumentTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1)
    version: int = Field(default=1, ge=1)
    sections: tuple[SectionSpec, ...] = Field(min_length=1)
    integration_checks: tuple[str, ...] = ()
    reader_facing: bool = False

    @model_validator(mode="after")
    def validate_template(self) -> DocumentTemplate:
        if len(set(self.keys)) != len(self.sections):
            raise ValueError("模板章节 key 必须唯一")
        if not self.required_keys:
            raise ValueError("模板至少需要一个必需章节")
        keys = set(self.keys)
        dependencies = {}
        for section in self.sections:
            if not set(section.depends_on) <= keys:
                raise ValueError(f"{section.key} 依赖了模板中不存在的章节")
            dependencies[section.key] = section.depends_on
        try:
            TopologicalSorter(dependencies).prepare()
        except CycleError as exc:
            raise ValueError("模板章节依赖成环") from exc
        return self

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(section.key for section in self.sections)

    @property
    def required_keys(self) -> set[str]:
        return {section.key for section in self.sections if section.required}

    @property
    def titles(self) -> dict[str, str]:
        return {section.key: section.title for section in self.sections}


PRODUCT_DESIGN_TEMPLATE = DocumentTemplate(
    id="product_design", name="产品设计文档",
    sections=tuple(SectionSpec(key=key, title=SECTION_TITLES[key]) for key in SECTION_KEYS),
)

MULTI_AGENT_WORKFLOW_TEMPLATE = DocumentTemplate(
    id="multi_agent_workflow", name="多智能体研发工作流方案",
    sections=(
        SectionSpec(key="scope", title="目标与交付边界",
                    purpose="明确适用工作流、范围和用户评审的交付物。",
                    minimum_done_when=("列出交付物与明确的范围边界",)),
        SectionSpec(key="roles_and_artifacts", title="角色与工件契约",
                    purpose="定义角色交接，并统一工件编号、测试报告字段与模块状态，供后续章节复用。",
                    minimum_done_when=("为每个 Agent 明确输入、输出及下游接收方",
                                       "给出全篇统一使用的工件编号、测试报告字段与模块状态词表"),
                    depends_on=("scope",)),
        SectionSpec(key="requirements_flow", title="需求澄清与设计确认",
                    depends_on=("roles_and_artifacts",),
                    minimum_done_when=("说明需求提出、澄清、确认、形成设计工件和通知变更的条件",)),
        SectionSpec(key="module_delivery", title="模块开发与测试门禁",
                    purpose="沿用角色与工件契约的编号和状态，定义模块级准入、通过及失败处理。",
                    depends_on=("roles_and_artifacts",),
                    minimum_done_when=("列出模块测试的输入与报告，以及通过和失败后各自流向",)),
        SectionSpec(key="failure_recovery", title="失败回退、复测与升级",
                    purpose="沿用前文的模块状态、报告编号和测试门禁。",
                    depends_on=("roles_and_artifacts", "module_delivery"),
                    minimum_done_when=("说明报告触发回退、修复责任、复测入口和超限升级条件",)),
        SectionSpec(key="integration_acceptance", title="联调与整体交付验收",
                    purpose="沿用已有工件、状态和编号，对照模块测试门禁与失败复测条件说明联调准入。",
                    depends_on=("roles_and_artifacts", "module_delivery", "failure_recovery"),
                    minimum_done_when=("说明联调准入、整体通过条件及需求到测试证据的追溯方式",),
                    target_done_when=("给出一条正常路径和一条失败复测路径供评审",)),
    ),
    integration_checks=(
        "模块测试门禁、失败回退和联调准入使用一致的状态与工件名称，待复测模块没有被当成已通过",
    ),
)

MEETING_PLAN_TEMPLATE = DocumentTemplate(
    id="meeting_plan", name="会议执行方案",
    sections=(
        SectionSpec(key="goal", title="会议目标", minimum_done_when=("写出会议决策目标",)),
        SectionSpec(key="participants", title="参会与角色"),
        SectionSpec(key="prework", title="会前准备"),
        SectionSpec(key="agenda", title="议程与时间盒", minimum_done_when=("明确议程各环节的时间安排",)),
        SectionSpec(key="decision", title="决策规则"),
        SectionSpec(key="outputs", title="会议产出"),
    ),
)

TEMPLATES = {t.id: t for t in (PRODUCT_DESIGN_TEMPLATE, MULTI_AGENT_WORKFLOW_TEMPLATE, MEETING_PLAN_TEMPLATE)}
TemplateInput = DocumentTemplate | Mapping[str, str] | Iterable[str] | None
TemplateConfirm = Callable[[DocumentTemplate, str], DocumentTemplate | bool | None]


def resolve_template(template: TemplateInput = None, *, slots: Iterable[str] | None = None,
                     document_type: str | None = None) -> DocumentTemplate:
    """Normalize API objects and the existing ordered keys/heading mapping."""
    selected_keys = tuple(sorted(slots, key=lambda key: (
        SECTION_KEYS.index(key) if key in SECTION_KEYS else len(SECTION_KEYS), key,
    ))) if isinstance(slots, (set, frozenset)) else tuple(slots or ())
    if document_type:
        if template is not None or selected_keys:
            raise ValueError("交付物类型与显式模板或槽位冲突")
        if document_type not in TEMPLATES:
            raise ValueError(f"未知交付物类型：{document_type}")
        return TEMPLATES[document_type]
    if isinstance(template, DocumentTemplate):
        if selected_keys and set(selected_keys) != set(template.keys):
            raise ValueError("显式槽位与模板章节不一致")
        return template
    if template is None and not selected_keys:
        return PRODUCT_DESIGN_TEMPLATE
    if isinstance(template, str):
        raise ValueError("模板须为对象、槽位序列或标题映射")
    template_keys = tuple(template) if template is not None else ()
    if selected_keys and template_keys and set(selected_keys) != set(template_keys):
        raise ValueError("显式槽位与模板章节不一致")
    if selected_keys and template_keys and not isinstance(slots, (set, frozenset)) and selected_keys != template_keys:
        raise ValueError("显式槽位与模板章节顺序不一致")
    headings = template if isinstance(template, Mapping) else SECTION_TITLES
    return DocumentTemplate(
        id="custom", name="自定义交付文档",
        sections=tuple(SectionSpec(key=key, title=headings.get(key, key))
                       for key in (template_keys or selected_keys)),
    )


class _TemplateProposal(BaseModel):
    recommendation: str
    reason: str
    name: str = ""
    sections: tuple[SectionSpec, ...] = ()
    integration_checks: tuple[str, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def normalize_model_lists(cls, data: Any) -> Any:
        """Accept one generated item as a list at the model boundary."""
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if isinstance(normalized.get("integration_checks"), str):
            check = normalized["integration_checks"].strip()
            normalized["integration_checks"] = [check] if check else []
        sections = normalized.get("sections")
        if isinstance(sections, (list, tuple)):
            normalized["sections"] = [
                {
                    key: ([value.strip()] if value.strip() else [])
                    if key in {"minimum_done_when", "target_done_when", "depends_on"}
                    and isinstance(value, str) else value
                    for key, value in section.items()
                }
                if isinstance(section, dict) else section
                for section in sections
            ]
        return normalized

    @model_validator(mode="after")
    def validate_recommendation(self) -> _TemplateProposal:
        if self.recommendation == "custom":
            self.to_template()
        elif self.recommendation not in TEMPLATES:
            raise ValueError("recommendation 必须为已注册类型或 custom")
        return self

    def to_template(self) -> DocumentTemplate:
        if self.recommendation != "custom":
            return TEMPLATES[self.recommendation]
        return DocumentTemplate(id="custom", name=self.name, sections=self.sections,
                                integration_checks=self.integration_checks)


_QUOTED_HEADING = r"(?:「[^」\r\n]+」|『[^』\r\n]+』|“[^”\r\n]+”)"
_EXPLICIT_OUTLINE = re.compile(
    rf"(?:章节(?:标题)?|(?:[一二三四五六七八九十\d]+(?:个)?)(?:节|章|部分)|(?:各节|各章)标题)"
    rf"[^。！？\r\n]{{0,32}}?依次(?:为|是|包括)\s*[：:]?\s*"
    rf"(?P<headings>{_QUOTED_HEADING}(?:\s*[、，,]?\s*{_QUOTED_HEADING})+)"
)
_LENGTH_RANGE = re.compile(r"(\d{2,4})\s*(?:到|至|[-–—~～])\s*(\d{2,4})\s*(?:个汉)?字")


def _explicit_outline(user_text: str) -> DocumentTemplate | None:
    match = _EXPLICIT_OUTLINE.search(user_text)
    if match is None:
        return None
    titles = [item[1:-1].strip() for item in re.findall(_QUOTED_HEADING, match["headings"])]
    if any(not title for title in titles) or len(set(titles)) != len(titles):
        return None
    minimum = maximum = None
    length_range = _LENGTH_RANGE.search(user_text)
    if length_range:
        lower, upper = map(int, length_range.groups())
        heading_chars = sum(len(title) + 6 for title in titles)
        minimum = max(1, (lower - heading_chars) // len(titles))
        maximum = (upper - heading_chars) // len(titles)
        if maximum < minimum:
            minimum = maximum = None
    title = re.search(r"《([^》\r\n]+)》", user_text[:match.start()])
    return DocumentTemplate(
        id="custom", name=title.group(1) if title else "自定义交付文档", reader_facing=True,
        sections=tuple(SectionSpec(key=f"section_{index}", title=title,
                                   min_chars=minimum, max_chars=maximum)
                       for index, title in enumerate(titles, start=1)),
    )


def propose_template(user_text: str, requester: Any) -> tuple[DocumentTemplate, str]:
    from .requester import OutputError

    outline = _explicit_outline(user_text)
    if outline:
        return outline, "沿用需求中明确给出的章节标题和顺序"
    registered = "\n".join(f"{key}: {value.name}（{'、'.join(value.titles.values())}）"
                           for key, value in TEMPLATES.items())
    payload = f"用户需求：{user_text}\n已注册交付物：\n{registered}"
    for attempt in range(2):
        try:
            proposal = requester.request(
                payload=payload,
                system="你负责推荐交付文档的章节结构。",
                instruct="只有已注册模板的章数、标题、顺序符合用户硬性要求时，才推荐该类型。"
                         "用户明确给出了不同的目录或章数时用 custom，并保留原有顺序与措辞。"
                         "没有指定结构时，按交付目的选择合适的注册类型或提出自定义章节。"
                         '每节以对象返回，例如 {"key":"scope","title":"范围","required":true,'
                         '"minimum_done_when":["写明范围边界"],"target_done_when":[],"depends_on":[]}。'
                         "验收条目、依赖和跨章节条件均用 JSON 字符串数组，即使只有一条。",
                spec={
                    "recommendation": ("str", "已注册类型 id 或 custom", True),
                    "reason": ("str", "推荐依据", True),
                    "name": ("str", "custom 文档名称", False),
                    "sections": ([dict], "custom 章节，含 key、title、purpose、required、minimum_done_when、target_done_when", False),
                    "integration_checks": ([str], "需要跨章节核对的条件", False),
                },
                ensure=["recommendation", "reason"], out_model=_TemplateProposal,
            )
            return proposal.to_template(), proposal.reason
        except OutputError as exc:
            if attempt:
                raise
            payload += f"\n上一次模板结构校验失败，请修正：{exc}"
    raise AssertionError("模板推荐未结束")
