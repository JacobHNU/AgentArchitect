"""人工确认门禁：暂停、审阅、恢复。

目的：在 LLM 标注之后、排序/摘要之前插入人工确认，支持三种模式：
- none：不启用；
- interactive：CLI 逐条确认；
- queue：写出 checkpoint 和 decisions 模板，人工填完后恢复。

TriggerFlow 对应关系：
- `async_pause_for` ≈ 写出 checkpoint 并返回 paused；
- `async_continue_with` ≈ 读取 decisions 后调用 resume_pipeline。

当前实现用 checkpoint + decisions 文件模拟 pause/resume，方便 CLI 和测试；
后续换成 TriggerFlow 时，只需要替换这一层驱动。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ..config import AppConfig
from ..contract import Category, Enrichment, Importance, NewsItem


class ReviewAction(str, Enum):
    approve = "approve"
    edit = "edit"
    reject = "reject"


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    news_id: str
    action: ReviewAction = ReviewAction.approve
    category: Category | None = None
    importance: Importance | None = None
    story_key: str | None = None
    reason: str | None = None
    reviewer: str = "local"


class ReviewBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReviewDecision]


@dataclass
class ReviewItem:
    item: NewsItem
    label: Enrichment


@dataclass
class ReviewCheckpoint:
    created_at: str
    threshold: float
    stats: dict
    items: list[NewsItem]
    labels: dict[str, Enrichment]
    pending: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "created_at": self.created_at,
            "threshold": self.threshold,
            "stats": self.stats,
            "items": [item.model_dump(mode="json") for item in self.items],
            "labels": {key: value.model_dump(mode="json") for key, value in self.labels.items()},
            "pending": self.pending,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ReviewCheckpoint":
        return cls(
            created_at=data["created_at"],
            threshold=float(data.get("threshold", 0.7)),
            stats=data.get("stats", {}),
            items=[NewsItem.model_validate(item) for item in data.get("items", [])],
            labels={
                key: Enrichment.model_validate(value)
                for key, value in data.get("labels", {}).items()
            },
            pending=list(data.get("pending", [])),
        )


@dataclass
class ReviewApplyResult:
    labels: dict[str, Enrichment]
    rejected: set[str]
    stats: dict


def select_review_items(
    items: list[NewsItem],
    labels: dict[str, Enrichment],
    threshold: float,
    review_all: bool = False,
) -> list[ReviewItem]:
    pending: list[ReviewItem] = []
    for item in items:
        label = labels.get(item.news_id)
        if label is None:
            continue
        if review_all or label.confidence < threshold:
            pending.append(ReviewItem(item, label))
    return pending


def apply_decisions(
    items: list[NewsItem],
    labels: dict[str, Enrichment],
    decisions: list[ReviewDecision],
    config: AppConfig,
) -> ReviewApplyResult:
    by_id = {item.news_id: item for item in items}
    decision_map = {decision.news_id: decision for decision in decisions}
    errors = [news_id for news_id in decision_map if news_id not in by_id]
    if errors:
        raise ValueError(f"decisions 包含未知 news_id: {errors[:5]}")

    updated = dict(labels)
    rejected: set[str] = set()
    counts = {"reviewed": len(decisions), "approved": 0, "edited": 0, "rejected": 0, "skipped": 0}

    for item in items:
        decision = decision_map.get(item.news_id)
        if decision is None:
            counts["skipped"] += 1
            continue
        if decision.action == ReviewAction.reject:
            rejected.add(item.news_id)
            updated.pop(item.news_id, None)
            counts["rejected"] += 1
            continue
        if decision.action == ReviewAction.edit:
            if decision.category is None or decision.importance is None or not decision.story_key:
                raise ValueError(f"edit 决策缺少 category/importance/story_key: {item.news_id}")
            updated[item.news_id] = Enrichment(
                news_id=item.news_id,
                category=decision.category,
                importance=decision.importance,
                story_key=decision.story_key.strip(),
                confidence=1.0,
            )
            counts["edited"] += 1
            continue
        counts["approved"] += 1

    return ReviewApplyResult(labels=updated, rejected=rejected, stats=counts)


def write_checkpoint(path: Path, checkpoint: ReviewCheckpoint) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(checkpoint.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


def load_checkpoint(path: Path) -> ReviewCheckpoint:
    return ReviewCheckpoint.from_dict(json.loads(path.read_text(encoding="utf-8")))


def write_decisions_template(path: Path, pending: list[ReviewItem]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    items = [
        {
            "news_id": review.item.news_id,
            "action": "approve",
            "category": review.label.category.value,
            "importance": review.label.importance.value,
            "story_key": review.label.story_key,
            "reason": "",
            "reviewer": "local",
        }
        for review in pending
    ]
    path.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")


def read_decisions(path: Path) -> list[ReviewDecision]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(ReviewBatch.model_validate(data).items)


def interactive_review(pending: list[ReviewItem], config: AppConfig) -> list[ReviewDecision]:
    """CLI 逐条确认；空输入默认 approve，EOF 时全部 approve。"""
    if not pending:
        return []
    print("\n=== 人工确认 ===")
    print("命令：a=通过，e=修改，r=拒绝，s=跳过（保留当前标签）")
    decisions: list[ReviewDecision] = []

    for index, review in enumerate(pending, 1):
        item, label = review.item, review.label
        print(
            f"\n[{index}/{len(pending)}] {item.raw_title}\n"
            f"  当前: {label.category.value} / {label.importance.value} / "
            f"{label.story_key} / confidence={label.confidence:.2f}"
        )
        try:
            action = input("操作 [a/e/r/s]: ").strip().lower() or "a"
        except EOFError:
            decisions.append(ReviewDecision(news_id=item.news_id))
            continue

        if action == "r":
            reason = input("拒绝原因（可空）: ").strip() or None
            decisions.append(ReviewDecision(news_id=item.news_id, action=ReviewAction.reject, reason=reason))
            continue
        if action == "e":
            category = input(f"分类 [{label.category.value}]: ").strip() or label.category.value
            importance = input(f"重要性 [{label.importance.value}]: ").strip() or label.importance.value
            story_key = input(f"story_key [{label.story_key}]: ").strip() or label.story_key
            try:
                Category(category)
                Importance(importance)
            except ValueError:
                print("分类或重要性不合法，保留原值")
                category, importance = label.category.value, label.importance.value
            decisions.append(
                ReviewDecision(
                    news_id=item.news_id,
                    action=ReviewAction.edit,
                    category=Category(category),
                    importance=Importance(importance),
                    story_key=story_key,
                )
            )
            continue
        # a / s / 其他输入都按通过处理
        decisions.append(ReviewDecision(news_id=item.news_id))
    return decisions


def write_review_log(path: Path, decisions: list[ReviewDecision]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for decision in decisions:
            handle.write(json.dumps(decision.model_dump(mode="json"), ensure_ascii=False) + "\n")
