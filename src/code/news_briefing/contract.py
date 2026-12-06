"""新闻简报数据契约。

目的：把“多源采集”和“下游处理”之间的边界固定为 NewsItem，后续去重、标注、
排序、摘要、渲染只依赖这些契约，不依赖具体数据源。

功能：
- Category / Importance：分类与重要性的闭集
- NewsItem：adapter 的统一产出
- Enrichment：LLM 标注结果
- SummaryItem：短标题、摘要与原文证据
- Briefing / BriefingItem：最终交付结构

使用方式：
    from src.code.news_briefing.contract import NewsItem, Category

    item = NewsItem(...)
    assert item.category == Category.unclassified
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Category(str, Enum):
    llm_model = "llm_model"
    llm_agent = "llm_agent"
    llm_industry = "llm_industry"
    software_tech = "software_tech"
    hardware_tech = "hardware_tech"
    software_market = "software_market"
    software_investment = "software_investment"
    other = "other"
    unclassified = "unclassified"


class Importance(str, Enum):
    very_high = "very_high"
    high = "high"
    medium = "medium"
    low = "low"
    very_low = "very_low"


class NewsItem(BaseModel):
    """adapter 的统一产出；入库时 category 一律为 unclassified。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_id: str = Field(min_length=1, max_length=64, description="稳定来源标识")
    source_name: str = Field(min_length=1, max_length=80, description="展示名称")
    news_id: str = Field(min_length=8, max_length=64, description="全局唯一、可复现")
    raw_title: str = Field(min_length=1, max_length=300, description="原文标题")
    raw_summary: str | None = Field(default=None, max_length=4000, description="原文简介")
    content_text: str | None = Field(default=None, max_length=20000, description="清洗后的正文")
    url: str = Field(min_length=1, max_length=1000, description="原文链接")
    author: str | None = Field(default=None, max_length=120, description="作者/媒体署名")
    published_at: datetime | None = Field(default=None, description="发布时间，带时区")
    category: Category = Field(default=Category.unclassified, description="入库时为 unclassified")
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("url 必须是 http/https")
        return value

    @field_validator("published_at")
    @classmethod
    def normalize_published_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Enrichment(BaseModel):
    """LLM 对一条新闻的标注。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    news_id: str = Field(min_length=8, max_length=64)
    category: Category = Field(description="七类之一或 other")
    importance: Importance = Field(description="五档重要性")
    story_key: str = Field(min_length=1, max_length=120, description="同一事件共享的短 slug")
    confidence: float = Field(default=0.5, ge=0, le=1)

    @field_validator("category")
    @classmethod
    def forbid_unclassified(cls, value: Category) -> Category:
        if value == Category.unclassified:
            raise ValueError("enrichment 的 category 不能是 unclassified")
        return value


class SummaryItem(BaseModel):
    """最终发布用的短标题、摘要与证据。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    news_id: str = Field(min_length=8, max_length=64)
    published_title: str = Field(min_length=1, max_length=60)
    published_summary: str = Field(min_length=1, max_length=200)
    evidence: str | None = Field(default=None, max_length=300, description="原文中支撑摘要的句子")


class BriefingItem(BaseModel):
    """最终交付的一条新闻。"""

    model_config = ConfigDict(extra="forbid")

    news_id: str
    title: str
    url: str
    source_id: str
    source_name: str
    published_at: datetime | None
    category: Category
    importance: Importance
    summary: str
    evidence: str | None = None


class Briefing(BaseModel):
    """一份可渲染、可归档的简报。"""

    model_config = ConfigDict(extra="forbid")

    date: str
    sections: dict[str, list[BriefingItem]] = Field(default_factory=dict)

    @property
    def item_count(self) -> int:
        return sum(len(items) for items in self.sections.values())

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
