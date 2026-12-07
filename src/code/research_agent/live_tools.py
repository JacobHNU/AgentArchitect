"""真实工具：Bing News RSS 搜索 + httpx 抓取网页正文。

工具遵守与 mock 工具相同的 `ToolSpec / ToolResult` 协议，因此可以直接
交给现有 Dispatcher 做白名单、参数校验、超时和错误转 observation。
"""

from __future__ import annotations

import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .tools import ToolResult, ToolSpec

BING_NEWS_URL = "https://www.bing.com/news/search"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}


class LiveSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=5, ge=1, le=10)


class LiveFetchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=8, max_length=500, pattern=r"^https?://")


def strip_html(raw: str) -> str:
    """去掉脚本、样式和标签，保留可读文本。"""
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = html.unescape(raw)
    return re.sub(r"\s+", " ", text).strip()


def unwrap_bing_link(link: str) -> str:
    """Bing RSS 的 link 常是 apiclick 跳转，尽量还原成发布方 URL。"""
    parsed = urllib.parse.urlparse(link)
    query = urllib.parse.parse_qs(parsed.query)
    target = query.get("url")
    if target and target[0].startswith(("http://", "https://")):
        return target[0]
    return link


def parse_bing_news(xml_text: str, limit: int = 5) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items: list[dict[str, Any]] = []
    for node in root.findall(".//item")[:limit]:
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        if not title or not link:
            continue
        source = ""
        for child in node:
            if child.tag.endswith("Source") and (child.text or "").strip():
                source = child.text.strip()
                break
        items.append(
            {
                "title": title,
                "url": unwrap_bing_link(link),
                "snippet": strip_html(node.findtext("description") or "")[:300],
                "published": (node.findtext("pubDate") or "").strip(),
                "source": source,
            }
        )
    return items


class LiveSearchNewsTool:
    spec = ToolSpec(
        name="search_news",
        description="用 Bing News RSS 搜索真实新闻，返回标题、链接、摘要、发布时间和来源。",
        args_model=LiveSearchArgs,
        side_effect="read",
        timeout_s=25.0,
        tags=("新闻", "news", "搜索", "search"),
    )

    async def run(self, query: str, limit: int = 5) -> ToolResult:
        try:
            async with httpx.AsyncClient(
                timeout=20.0, headers=HEADERS, follow_redirects=True
            ) as client:
                response = await client.get(
                    BING_NEWS_URL,
                    # 只传 q + format；附加 mkt/cc/setlang 时 Bing 会返回 HTML 搜索页
                    params={"q": query, "format": "rss"},
                )
                response.raise_for_status()
            if "<rss" not in response.text[:200].lower():
                return ToolResult(
                    ok=False,
                    error=f"search_failed: 返回不是 RSS（content-type={response.headers.get('content-type')}）",
                )
            items = parse_bing_news(response.text, limit)
        except Exception as exc:
            return ToolResult(ok=False, error=f"search_failed: {type(exc).__name__}: {exc}")
        return ToolResult(
            ok=True,
            data={"items": items, "query": query},
            meta={"count": len(items), "source": "bing-news"},
        )


class LiveFetchPageTool:
    spec = ToolSpec(
        name="fetch_page",
        description="抓取指定 URL 的网页正文，返回最终地址和纯文本节选。",
        args_model=LiveFetchArgs,
        side_effect="read",
        timeout_s=25.0,
        tags=("网页", "page", "读取", "fetch"),
    )

    async def run(self, url: str) -> ToolResult:
        try:
            async with httpx.AsyncClient(
                timeout=20.0, headers=HEADERS, follow_redirects=True
            ) as client:
                response = await client.get(url)
                response.raise_for_status()
        except Exception as exc:
            return ToolResult(ok=False, error=f"fetch_failed: {type(exc).__name__}: {exc}")

        text = strip_html(response.text)
        return ToolResult(
            ok=True,
            data={
                "url": str(response.url),
                "status": response.status_code,
                "content": text[:4000],
            },
            meta={"url": str(response.url), "chars": len(text)},
        )
