"""Demo adapter：读取本地 fixture，保证流水线可离线跑通。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import SourceConfig
from ..contract import NewsItem
from .base import FetchResult, NewsAdapter, build_news_item

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "demo_articles.json"


class DemoAdapter(NewsAdapter):
    async def fetch(self, since: datetime, until: datetime) -> FetchResult:
        now = datetime.now(timezone.utc)
        entries = json.loads(FIXTURE.read_text(encoding="utf-8"))
        items: list[NewsItem] = []
        for entry in entries[: self.source.limit]:
            published = now - timedelta(hours=float(entry.get("age_hours", 1)))
            items.append(
                build_news_item(
                    self.source,
                    native_id=entry.get("native_id"),
                    title=entry["raw_title"],
                    url=entry["url"],
                    raw_summary=entry.get("raw_summary"),
                    content_text=entry.get("content_text"),
                    author=entry.get("author"),
                    published_at=published,
                )
            )
        return FetchResult(
            source_id=self.source.source_id,
            source_name=self.source.name,
            items=items,
        )
