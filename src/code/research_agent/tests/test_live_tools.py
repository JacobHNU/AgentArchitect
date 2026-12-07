"""真实工具解析逻辑测试（不发起网络请求）。"""

from __future__ import annotations

from src.code.research_agent.live_tools import (
    parse_bing_news,
    strip_html,
    unwrap_bing_link,
)

RSS_FIXTURE = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:news="https://www.bing.com/news/search?q=OpenAI">
  <channel>
    <item>
      <title>OpenAI 发布新模型</title>
      <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3A%2F%2Fexample.com%2Fopenai&amp;tid=1</link>
      <description>&lt;p&gt;OpenAI 发布新模型，推理能力提升。&lt;/p&gt;</description>
      <pubDate>Sat, 05 Dec 2026 18:44:00 GMT</pubDate>
      <news:Source>Example News</news:Source>
    </item>
    <item>
      <title>第二条</title>
      <link>https://example.com/second</link>
      <description>摘要二</description>
      <pubDate>Sat, 05 Dec 2026 17:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


def test_strip_html_removes_script_and_tags():
    raw = "<script>alert(1)</script><style>.x{color:red}</style><p>Hello&nbsp;&amp; world</p>"
    assert strip_html(raw) == "Hello & world"


def test_unwrap_bing_link_returns_publisher_url():
    link = (
        "http://www.bing.com/news/apiclick.aspx?ref=FexRss"
        "&url=https%3A%2F%2Fexample.com%2Fopenai&tid=1"
    )
    assert unwrap_bing_link(link) == "https://example.com/openai"
    assert unwrap_bing_link("https://example.com/second") == "https://example.com/second"


def test_parse_bing_news_extracts_items():
    items = parse_bing_news(RSS_FIXTURE)

    assert len(items) == 2
    assert items[0]["title"] == "OpenAI 发布新模型"
    assert items[0]["url"] == "https://example.com/openai"
    assert items[0]["source"] == "Example News"
    assert "推理能力提升" in items[0]["snippet"]
    assert items[1]["url"] == "https://example.com/second"


def test_parse_bing_news_respects_limit():
    assert len(parse_bing_news(RSS_FIXTURE, limit=1)) == 1
