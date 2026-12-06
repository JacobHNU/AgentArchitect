"""RSS / Atom adapter。"""

from __future__ import annotations

import time
from datetime import datetime

import feedparser
import httpx

from ..contract import NewsItem
from .base import FetchResult, NewsAdapter, build_news_item, clean_html


class RSSAdapter(NewsAdapter):
    async def fetch(self, since: datetime, until: datetime) -> FetchResult:
        started = time.perf_counter()
        if not self.source.url:
            return FetchResult(self.source.source_id, self.source.name, error="RSS 源缺少 url")

        try:
            async with httpx.AsyncClient(
                timeout=15.0, follow_redirects=True, headers={"User-Agent": "news-briefing/0.1"}
            ) as client:
                response = await client.get(self.source.url)
                response.raise_for_status()
        except Exception as exc:
            return FetchResult(
                self.source.source_id,
                self.source.name,
                error=f"{type(exc).__name__}: {str(exc)[:200]}",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )

        feed = feedparser.parse(response.content)
        items: list[NewsItem] = []
        for entry in feed.entries[: self.source.limit]:
            try:
                title = entry.get("title") or ""
                link = entry.get("link") or entry.get("id") or ""
                if not title or not link:
                    continue
                summary = entry.get("summary") or entry.get("description")
                content = None
                if entry.get("content"):
                    content = entry.content[0].get("value")
                published = (
                    entry.get("published_parsed")
                    or entry.get("updated_parsed")
                    or entry.get("published")
                    or entry.get("updated")
                )
                items.append(
                    build_news_item(
                        self.source,
                        native_id=entry.get("id") or entry.get("guid") or link,
                        title=title,
                        url=link,
                        raw_summary=summary,
                        content_text=content or summary,
                        author=entry.get("author"),
                        published_at=published,
                    )
                )
            except Exception:
                continue

        return FetchResult(
            source_id=self.source.source_id,
            source_name=self.source.name,
            items=items,
            error=None if items else "feed 中没有可用条目",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
