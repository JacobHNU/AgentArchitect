"""语义聚类、选代表与跨批次近似去重。"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from ..config import AppConfig
from ..contract import Enrichment, NewsItem

ASCII_RE = re.compile(r"[a-zA-Z0-9]+")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class SelectedItem:
    item: NewsItem
    label: Enrichment


def title_tokens(title: str) -> set[str]:
    text = title.lower()
    tokens = set(ASCII_RE.findall(text))
    cjk = "".join(CJK_RE.findall(text))
    tokens.update(cjk[i : i + 2] for i in range(max(0, len(cjk) - 1)))
    return {token for token in tokens if token}


def jaccard(left: str, right: str) -> float:
    a, b = title_tokens(left), title_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _rank(label: Enrichment, item: NewsItem, config: AppConfig):
    published = item.published_at or datetime.max.replace(tzinfo=timezone.utc)
    return (
        -config.categories.importance_scores.get(label.importance, 0),
        published,
        -len(item.content_text or ""),
    )


def select_representatives(
    items: list[NewsItem],
    labels: dict[str, Enrichment],
    config: AppConfig,
) -> tuple[list[SelectedItem], int, int]:
    """按 story_key 分组选代表，再对跨 key 的高相似标题做一次代码合并。"""
    groups: dict[str, list[SelectedItem]] = defaultdict(list)
    for item in items:
        label = labels.get(item.news_id)
        if label is None:
            continue
        groups[label.story_key.strip().lower()].append(SelectedItem(item, label))

    selected: list[SelectedItem] = []
    for candidates in groups.values():
        candidates.sort(key=lambda pair: _rank(pair.label, pair.item, config))
        selected.append(candidates[0])

    dropped = sum(len(group) - 1 for group in groups.values())

    merged: list[SelectedItem] = []
    for candidate in sorted(selected, key=lambda pair: _rank(pair.label, pair.item, config)):
        duplicate_of = None
        for existing in merged:
            if existing.label.category != candidate.label.category:
                continue
            if jaccard(existing.item.raw_title, candidate.item.raw_title) >= 0.6:
                duplicate_of = existing
                break
        if duplicate_of is None:
            merged.append(candidate)
        else:
            dropped += 1

    merged.sort(key=lambda pair: _rank(pair.label, pair.item, config))
    return merged, dropped, len(groups)
