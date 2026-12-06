"""三种输出渲染：txt、md、json。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..config import AppConfig
from ..contract import Briefing, BriefingItem, Category
from .dedupe import SelectedItem
from .summarize import SummaryResult, fallback_summary


def build_briefing(
    items: list[SelectedItem],
    summaries: SummaryResult,
    config: AppConfig,
    date: str | None = None,
) -> Briefing:
    date = date or datetime.now().astimezone().date().isoformat()
    sections: dict[str, list[BriefingItem]] = {}

    for pair in items:
        summary = summaries.summaries.get(pair.item.news_id) or fallback_summary(pair, config)
        category = pair.label.category
        section = config.categories.names.get(category, category.value)
        sections.setdefault(section, []).append(
            BriefingItem(
                news_id=pair.item.news_id,
                title=summary.published_title,
                url=pair.item.url,
                source_id=pair.item.source_id,
                source_name=pair.item.source_name,
                published_at=pair.item.published_at,
                category=category,
                importance=pair.label.importance,
                summary=summary.published_summary,
                evidence=summary.evidence,
            )
        )

    ordered = {config.categories.names[c]: sections[config.categories.names[c]] for c in config.categories.order if config.categories.names[c] in sections}
    for key, value in sections.items():
        if key not in ordered:
            ordered[key] = value
    return Briefing(date=date, sections=ordered)


def render_txt(briefing: Briefing) -> str:
    lines = [f"科技新闻简报 {briefing.date}", ""]
    for section, items in briefing.sections.items():
        lines.append(f"【{section}】")
        for index, item in enumerate(items, 1):
            lines.append(f"{index}. {item.title}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_md(briefing: Briefing) -> str:
    lines = [f"# 科技新闻简报 {briefing.date}", ""]
    for section, items in briefing.sections.items():
        lines.append(f"## {section}")
        lines.append("")
        for item in items:
            time_text = item.published_at.astimezone().strftime("%m-%d %H:%M") if item.published_at else "时间未知"
            lines.append(f"- [{item.title}]({item.url})")
            lines.append(f"  {item.summary}")
            lines.append(f"  *{item.source_name} · {time_text}*")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_json(briefing: Briefing) -> str:
    return json.dumps(briefing.model_dump(mode="json"), ensure_ascii=False, indent=2)


def write_outputs(briefing: Briefing, config: AppConfig) -> dict[str, Path]:
    out_dir = config.output.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "txt": out_dir / f"briefing_{briefing.date}.txt",
        "md": out_dir / f"briefing_{briefing.date}.md",
        "json": out_dir / f"briefing_{briefing.date}.json",
    }
    paths["txt"].write_text(render_txt(briefing), encoding="utf-8")
    paths["md"].write_text(render_md(briefing), encoding="utf-8")
    paths["json"].write_text(render_json(briefing), encoding="utf-8")
    return paths
