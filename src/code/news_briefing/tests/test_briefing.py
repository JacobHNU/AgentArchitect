"""新闻简报核心规则测试。"""

from __future__ import annotations

from datetime import datetime, timezone

from src.code.news_briefing.adapters.base import canonical_url, make_news_id
from src.code.news_briefing.config import load_config
from src.code.news_briefing.contract import Category, Enrichment, Importance, NewsItem
from src.code.news_briefing.pipeline.dedupe import SelectedItem, jaccard
from src.code.news_briefing.pipeline.ingest import rule_dedupe
from src.code.news_briefing.pipeline.rank import trim_items
from src.code.news_briefing.pipeline.render import build_briefing, render_md
from src.code.news_briefing.pipeline.summarize import SummaryResult
from src.code.news_briefing.contract import SummaryItem


def make_item(index: int, title: str | None = None, source: str = "demo") -> NewsItem:
    return NewsItem(
        source_id=source,
        source_name="Demo",
        news_id=make_news_id(source, str(index), f"https://example.com/{source}/{index}"),
        raw_title=title or f"新闻标题 {index}",
        raw_summary="这是一条测试摘要。",
        content_text="这是一条测试正文，包含足够的信息用于摘要。",
        url=f"https://example.com/{source}/{index}",
        published_at=datetime(2026, 12, 6, 8, tzinfo=timezone.utc),
    )


def label(item: NewsItem, category: Category, importance: Importance = Importance.medium) -> Enrichment:
    return Enrichment(
        news_id=item.news_id,
        category=category,
        importance=importance,
        story_key=f"story-{item.news_id}",
    )


def test_canonical_url_and_news_id_stable():
    url = "https://Example.com/a/?utm_source=x&b=1#frag"
    assert canonical_url(url) == "https://example.com/a?b=1"
    assert make_news_id("demo", "1", url) == make_news_id("demo", "1", url)
    # 没有原生 ID 时按规范化 URL 生成，因此同一 URL 在不同来源下是同一个全局 ID
    assert make_news_id("demo", None, url) == make_news_id("other", None, url)


def test_rule_dedupe_by_url_and_title():
    item1 = make_item(1, "OpenAI 发布 GPT-5.2")
    item2 = NewsItem(**{**item1.model_dump(), "news_id": "a" * 24, "url": "https://example.com/other"})
    unique, dropped = rule_dedupe([item1, item2])
    assert len(unique) == 1
    assert dropped == 1


def test_trim_keeps_each_available_category():
    config = load_config()
    categories = config.categories.order
    items = []
    for index, category in enumerate(categories):
        item = make_item(index, f"{category.value} 新闻")
        items.append(SelectedItem(item, label(item, category)))
    trimmed = trim_items(items, config)
    assert len(trimmed.items) == len(categories)
    assert {pair.label.category for pair in trimmed.items} == set(categories)


def test_jaccard_similar_titles():
    assert jaccard("OpenAI 发布 GPT-5.2", "OpenAI 发布 GPT 5.2") > 0.5
    assert jaccard("OpenAI 发布模型", "Rust 发布新版本") < 0.2


def test_render_md_contains_link_and_summary():
    config = load_config()
    item = make_item(1, "OpenAI 发布 GPT-5.2")
    pair = SelectedItem(item, label(item, Category.llm_model, Importance.very_high))
    summaries = SummaryResult(
        summaries={
            item.news_id: SummaryItem(
                news_id=item.news_id,
                published_title="OpenAI 发布 GPT-5.2",
                published_summary="推理与工具调用能力提升。",
                evidence="OpenAI 发布 GPT-5.2",
            )
        }
    )
    briefing = build_briefing([pair], summaries, config, date="2026-12-06")
    md = render_md(briefing)
    assert item.url in md
    assert "推理与工具调用能力提升" in md
    assert "大模型之模型本身" in md
