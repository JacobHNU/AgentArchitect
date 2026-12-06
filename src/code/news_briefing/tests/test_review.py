"""人工确认门禁测试。"""

from __future__ import annotations

from datetime import datetime, timezone

from src.code.news_briefing.adapters.base import make_news_id
from src.code.news_briefing.config import load_config
from src.code.news_briefing.contract import Category, Enrichment, Importance, NewsItem
from src.code.news_briefing.pipeline.review import (
    ReviewAction,
    ReviewCheckpoint,
    ReviewDecision,
    apply_decisions,
    load_checkpoint,
    select_review_items,
    write_checkpoint,
)


def make_item(index: int, confidence: float = 0.5):
    item = NewsItem(
        source_id="demo",
        source_name="Demo",
        news_id=make_news_id("demo", str(index), f"https://example.com/{index}"),
        raw_title=f"新闻 {index}",
        raw_summary="摘要",
        content_text="正文",
        url=f"https://example.com/{index}",
        published_at=datetime(2026, 12, 6, 8, tzinfo=timezone.utc),
    )
    label = Enrichment(
        news_id=item.news_id,
        category=Category.llm_model,
        importance=Importance.medium,
        story_key=f"story-{index}",
        confidence=confidence,
    )
    return item, label


def test_select_review_items_by_threshold():
    item1, label1 = make_item(1, confidence=0.4)
    item2, label2 = make_item(2, confidence=0.9)
    pending = select_review_items([item1, item2], {item1.news_id: label1, item2.news_id: label2}, 0.7)
    assert [review.item.news_id for review in pending] == [item1.news_id]


def test_apply_edit_and_reject():
    config = load_config()
    item1, label1 = make_item(1)
    item2, label2 = make_item(2)
    item3, label3 = make_item(3)
    items = [item1, item2, item3]
    labels = {item.news_id: label for item, label in [(item1, label1), (item2, label2), (item3, label3)]}

    decisions = [
        ReviewDecision(
            news_id=item1.news_id,
            action=ReviewAction.edit,
            category=Category.llm_agent,
            importance=Importance.high,
            story_key="edited-story",
        ),
        ReviewDecision(news_id=item2.news_id, action=ReviewAction.reject, reason="重复"),
        ReviewDecision(news_id=item3.news_id, action=ReviewAction.approve),
    ]
    result = apply_decisions(items, labels, decisions, config)

    assert result.labels[item1.news_id].category == Category.llm_agent
    assert result.labels[item1.news_id].importance == Importance.high
    assert result.labels[item1.news_id].story_key == "edited-story"
    assert result.labels[item1.news_id].confidence == 1.0
    assert item2.news_id in result.rejected and item2.news_id not in result.labels
    assert result.stats == {"reviewed": 3, "approved": 1, "edited": 1, "rejected": 1, "skipped": 0}


def test_checkpoint_roundtrip(tmp_path):
    item, label = make_item(1)
    checkpoint = ReviewCheckpoint(
        created_at="2026-12-06T08:00:00+08:00",
        threshold=0.7,
        stats={"fetched": 1},
        items=[item],
        labels={item.news_id: label},
        pending=[item.news_id],
    )
    path = tmp_path / "checkpoint.json"
    write_checkpoint(path, checkpoint)
    loaded = load_checkpoint(path)
    assert loaded.threshold == 0.7
    assert loaded.pending == [item.news_id]
    assert loaded.items[0].news_id == item.news_id
    assert loaded.labels[item.news_id].story_key == label.story_key
