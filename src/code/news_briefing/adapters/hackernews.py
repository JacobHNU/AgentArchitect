"""Hacker News adapter：Firebase topstories。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime

import httpx

from ..contract import NewsItem
from .base import FetchResult, NewsAdapter, build_news_item, clean_html, parse_datetime

TOP = "https://hacker-news.firebaseio.com/v0/topstories.json"
ITEM = "https://hacker-news.firebaseio.com/v0/item/{id}.json"


class HackerNewsAdapter(NewsAdapter):
    async def fetch(self, since: datetime, until: datetime) -> FetchResult:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.get(TOP)
                response.raise_for_status()
                ids = response.json()[: self.source.limit]

                sem = asyncio.Semaphore(8)

                async def one(item_id: int):
                    async with sem:
                        try:
                            item = (await client.get(ITEM.format(id=item_id))).json()
                            if not item or item.get("type") != "story" or not item.get("title"):
                                return None
                            url = item.get("url") or f"https://news.ycombinator.com/item?id={item_id}"
                            text = clean_html(item.get("text"))
                            score = item.get("score", 0)
                            comments = item.get("descendants", 0)
                            return build_news_item(
                                self.source,
                                native_id=str(item_id),
                                title=item["title"],
                                url=url,
                                raw_summary=text or f"{score} points, {comments} comments",
                                content_text=text,
                                author=item.get("by"),
                                published_at=parse_datetime(item.get("time")),
                            )
                        except Exception:
                            return None

                results = await asyncio.gather(*(one(item_id) for item_id in ids))
        except Exception as exc:
            return FetchResult(
                self.source.source_id,
                self.source.name,
                error=f"{type(exc).__name__}: {str(exc)[:200]}",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )

        items: list[NewsItem] = [item for item in results if item is not None]
        return FetchResult(
            source_id=self.source.source_id,
            source_name=self.source.name,
            items=items,
            error=None if items else "topstories 中没有可用条目",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
