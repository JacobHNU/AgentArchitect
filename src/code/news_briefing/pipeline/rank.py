"""规则排序与裁剪。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from ..config import AppConfig
from ..contract import Category
from .dedupe import SelectedItem


@dataclass
class TrimResult:
    items: list[SelectedItem]
    per_category: dict[str, int]
    per_source: dict[str, int]


def sort_items(items: list[SelectedItem], config: AppConfig) -> list[SelectedItem]:
    order = {category: index for index, category in enumerate(config.categories.order)}
    return sorted(
        items,
        key=lambda pair: (
            order.get(pair.label.category, 999),
            -config.categories.importance_scores.get(pair.label.importance, 0),
            -(pair.item.published_at.timestamp() if pair.item.published_at else 0),
        ),
    )


def trim_items(items: list[SelectedItem], config: AppConfig) -> TrimResult:
    total_limit = config.categories.total_items
    category_limit = config.categories.per_category
    source_limit = config.categories.per_source
    apply_source_cap = len({pair.item.source_id for pair in items}) > 1

    chosen: list[SelectedItem] = []
    chosen_ids: set[str] = set()
    category_count: Counter[Category] = Counter()
    source_count: Counter[str] = Counter()

    def can_take(item: SelectedItem) -> bool:
        if len(chosen) >= total_limit or item.item.news_id in chosen_ids:
            return False
        if category_count[item.label.category] >= category_limit:
            return False
        if apply_source_cap and source_count[item.item.source_id] >= source_limit:
            return False
        return True

    def take(item: SelectedItem) -> None:
        chosen.append(item)
        chosen_ids.add(item.item.news_id)
        category_count[item.label.category] += 1
        source_count[item.item.source_id] += 1

    # 第一遍：每个有内容的类别至少保留一条，保证简报不丢整类
    seen_categories: set[Category] = set()
    for item in items:
        if len(chosen) >= total_limit:
            break
        if item.label.category in seen_categories:
            continue
        if apply_source_cap and source_count[item.item.source_id] >= source_limit:
            continue
        take(item)
        seen_categories.add(item.label.category)

    # 第二遍：按排序填充剩余名额
    for item in items:
        if can_take(item):
            take(item)

    # 第三遍：配额过紧时放宽，保证 10–12 条
    if len(chosen) < total_limit:
        for item in items:
            if len(chosen) >= total_limit:
                break
            if item.item.news_id in chosen_ids:
                continue
            take(item)

    chosen = sort_items(chosen, config)
    return TrimResult(
        items=chosen,
        per_category={key.value: value for key, value in category_count.items()},
        per_source=dict(source_count),
    )
