"""Adapter 基类与通用工具。

目的：所有数据源只负责“抓取 + 映射为 NewsItem”，不参与去重、分类、摘要。
功能：
- FetchResult / NewsAdapter 统一接口
- canonical_url / make_news_id / clean_html / parse_datetime
使用方式：
    from src.code.news_briefing.adapters.base import NewsAdapter, FetchResult

    class MyAdapter(NewsAdapter):
        async def fetch(self, since, until): ...
"""

from __future__ import annotations

import hashlib
import html
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import struct_time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..config import SourceConfig
from ..contract import NewsItem

TRACKING_KEYS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source",
}
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def canonical_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        query = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in TRACKING_KEYS
        ]
        path = parts.path.rstrip("/") or "/"
        return urlunsplit(
            (parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), "")
        )
    except Exception:
        return url.strip()


def make_news_id(source_id: str, native_id: str | None, url: str) -> str:
    key = f"{source_id}:{native_id}" if native_id else canonical_url(url)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def clean_html(value: str | None) -> str | None:
    if not value:
        return None
    text = html.unescape(TAG_RE.sub(" ", value))
    text = WS_RE.sub(" ", text).strip()
    return text or None


def truncate(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def parse_datetime(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, struct_time):
        return datetime(*value[:6], tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = parsedate_to_datetime(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except Exception:
            pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return None
    return None


def build_news_item(
    source: SourceConfig,
    *,
    native_id: str | None,
    title: str,
    url: str,
    raw_summary: str | None = None,
    content_text: str | None = None,
    author: str | None = None,
    published_at: datetime | None = None,
) -> NewsItem:
    return NewsItem(
        source_id=source.source_id,
        source_name=source.name,
        news_id=make_news_id(source.source_id, native_id, url),
        raw_title=truncate(clean_html(title) or title.strip(), 300) or title.strip(),
        raw_summary=truncate(clean_html(raw_summary), 4000),
        content_text=truncate(clean_html(content_text), 20000),
        url=url,
        author=truncate(clean_html(author), 120),
        published_at=parse_datetime(published_at),
    )


@dataclass
class FetchResult:
    source_id: str
    source_name: str
    items: list[NewsItem] = field(default_factory=list)
    error: str | None = None
    elapsed_ms: int = 0


class NewsAdapter(ABC):
    def __init__(self, source: SourceConfig):
        self.source = source

    @abstractmethod
    async def fetch(self, since: datetime, until: datetime) -> FetchResult:
        raise NotImplementedError
