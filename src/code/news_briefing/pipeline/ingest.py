"""采集、契约校验、规则去重与相关性过滤。"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError

from ..adapters.base import NewsAdapter, canonical_url
from ..config import AppConfig
from ..contract import NewsItem

BLOCK_WORDS = (
    "sports", "celebrity", "movie", "music", "football", "basketball",
    "娱乐", "明星", "体育", "足球", "篮球", "电影", "音乐",
)
TITLE_NOISE = re.compile(r"[\s\-—_:：,，。.!！?？|/\\()（）\[\]【】\"'“”‘’]+")


@dataclass
class FetchReport:
    source_id: str
    source_name: str
    count: int = 0
    error: str | None = None
    elapsed_ms: int = 0


@dataclass
class IngestResult:
    items: list[NewsItem] = field(default_factory=list)
    reports: list[FetchReport] = field(default_factory=list)
    duplicates: int = 0
    filtered: int = 0


def normalize_title(title: str) -> str:
    return TITLE_NOISE.sub("", title.lower())


def rule_dedupe(items: list[NewsItem]) -> tuple[list[NewsItem], int]:
    """按 news_id、规范化 URL、标题指纹去重；保留正文更长的一条。"""
    unique: list[NewsItem] = []
    seen: dict[str, int] = {}
    dropped = 0

    for item in items:
        keys = [
            f"id:{item.news_id}",
            f"url:{canonical_url(item.url)}",
            f"title:{normalize_title(item.raw_title)}",
        ]
        existing_index = next((seen[key] for key in keys if key in seen), None)
        if existing_index is None:
            index = len(unique)
            unique.append(item)
            for key in keys:
                seen[key] = index
            continue

        dropped += 1
        current = unique[existing_index]
        if len(item.content_text or "") > len(current.content_text or ""):
            unique[existing_index] = item
    return unique, dropped


def relevance_filter(items: list[NewsItem], since: datetime) -> tuple[list[NewsItem], int]:
    kept: list[NewsItem] = []
    dropped = 0
    for item in items:
        if item.published_at is not None and item.published_at < since:
            dropped += 1
            continue
        title = item.raw_title.lower()
        if any(word in title for word in BLOCK_WORDS):
            dropped += 1
            continue
        kept.append(item)

    kept.sort(key=lambda x: x.published_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return kept, dropped


async def fetch_all(
    adapters: list[NewsAdapter],
    window_hours: int,
    concurrency: int = 5,
) -> tuple[list[NewsItem], list[FetchReport]]:
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=window_hours)
    sem = asyncio.Semaphore(concurrency)

    async def one(adapter: NewsAdapter):
        async with sem:
            try:
                return await adapter.fetch(since, now)
            except Exception as exc:
                return exc

    results = await asyncio.gather(*(one(adapter) for adapter in adapters))
    items: list[NewsItem] = []
    reports: list[FetchReport] = []

    for adapter, result in zip(adapters, results):
        if isinstance(result, Exception):
            reports.append(
                FetchReport(adapter.source.source_id, adapter.source.name, error=f"{type(result).__name__}: {result}")
            )
            continue
        valid: list[NewsItem] = []
        for item in result.items:
            try:
                valid.append(NewsItem.model_validate(item.model_dump()))
            except ValidationError:
                continue
        items.extend(valid)
        reports.append(
            FetchReport(
                result.source_id,
                result.source_name,
                count=len(valid),
                error=result.error,
                elapsed_ms=result.elapsed_ms,
            )
        )
    return items, reports


async def ingest(adapters: list[NewsAdapter], config: AppConfig) -> IngestResult:
    raw_items, reports = await fetch_all(
        adapters,
        window_hours=config.output.window_hours,
        concurrency=max(2, min(8, len(adapters) * 2)),
    )
    unique, duplicates = rule_dedupe(raw_items)
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=config.output.window_hours)
    filtered_items, filtered = relevance_filter(unique, since)
    return IngestResult(
        items=filtered_items[: config.output.candidate_limit],
        reports=reports,
        duplicates=duplicates,
        filtered=filtered,
    )
