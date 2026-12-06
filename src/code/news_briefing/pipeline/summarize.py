"""并行摘要：短标题、摘要与原文证据。"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field

from agently import Agently
from pydantic import ValidationError

from ..adapters.base import truncate
from ..config import AppConfig, LLM_AVAILABLE
from ..contract import SummaryItem
from .dedupe import SelectedItem
from .llm_spec import to_spec

SUMMARY_SPEC = to_spec(SummaryItem)
WS_RE = re.compile(r"\s+")


def _norm(text: str) -> str:
    return WS_RE.sub("", text).lower()


def _source_text(item) -> str:
    return "\n".join(
        part for part in (item.raw_title, item.raw_summary, item.content_text) if part
    )


@dataclass
class SummaryResult:
    summaries: dict[str, SummaryItem] = field(default_factory=dict)
    fallback: int = 0
    errors: list[str] = field(default_factory=list)


def _prompt(config: AppConfig) -> str:
    return f"""请为这条科技新闻生成短标题和摘要，只输出 JSON，不解释。

要求：
- published_title：不超过 {config.output.title_max_chars} 个字符，保留关键信息，不加引号；
- published_summary：1–2 句，不超过 {config.output.summary_max_chars} 个字符；
- evidence：从给定原文中逐字复制一句支撑摘要的话，不要改写；
- 只能使用给定内容，不得引入外部事实，不得生成链接；
- news_id 必须与输入一致。
"""


def _call_one(pair: SelectedItem, config: AppConfig) -> SummaryItem | None:
    item = pair.item
    source = _source_text(item)

    def guard(data, context=None):
        try:
            summary = SummaryItem.model_validate(data)
        except ValidationError as exc:
            return {"ok": False, "reason": str(exc)[:300]}
        if summary.news_id != item.news_id:
            return {"ok": False, "reason": "news_id 与输入不一致"}
        if len(summary.published_title) > config.output.title_max_chars:
            return {"ok": False, "reason": "短标题超过长度限制"}
        if len(summary.published_summary) > config.output.summary_max_chars:
            return {"ok": False, "reason": "摘要超过长度限制"}
        if not summary.evidence or _norm(summary.evidence) not in _norm(source):
            return {"ok": False, "reason": "evidence 不是原文子串"}
        return {"ok": True}

    payload = json.dumps(
        {
            "news_id": item.news_id,
            "title": item.raw_title,
            "source": item.source_name,
            "summary": item.raw_summary,
            "content": (item.content_text or "")[:1600],
        },
        ensure_ascii=False,
    )
    agent = (
        Agently.create_agent()
        .system("你是严谨的科技新闻编辑，只输出 JSON。")
        .input(payload)
        .instruct(_prompt(config))
        .output(SUMMARY_SPEC, format="json")
    )
    try:
        data = agent.start(
            ensure_keys=["news_id", "published_title", "published_summary", "evidence"],
            validate_handler=guard,
            max_retries=1,
            raise_ensure_failure=False,
        )
        return SummaryItem.model_validate(data)
    except Exception:
        return None


def fallback_summary(pair: SelectedItem, config: AppConfig) -> SummaryItem:
    item = pair.item
    summary = item.raw_summary or item.content_text or item.raw_title
    return SummaryItem(
        news_id=item.news_id,
        published_title=truncate(item.raw_title, config.output.title_max_chars) or item.raw_title,
        published_summary=truncate(summary, config.output.summary_max_chars) or item.raw_title,
        evidence=None,
    )


async def summarize_items(
    items: list[SelectedItem],
    config: AppConfig,
    use_llm: bool = True,
) -> SummaryResult:
    result = SummaryResult()
    sem = asyncio.Semaphore(config.output.concurrency)

    async def one(pair: SelectedItem):
        if not (use_llm and LLM_AVAILABLE):
            return None
        async with sem:
            return await asyncio.to_thread(_call_one, pair, config)

    outcomes = await asyncio.gather(*(one(pair) for pair in items))
    for pair, outcome in zip(items, outcomes):
        if outcome is not None:
            result.summaries[pair.item.news_id] = outcome
        else:
            result.summaries[pair.item.news_id] = fallback_summary(pair, config)
            result.fallback += 1
    return result
