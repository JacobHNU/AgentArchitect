"""LLM 标注：分类、重要性、story_key。

原则：LLM 只输出标签，不决定排序和裁剪；代码负责校验、降级和后续聚类。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field

from agently import Agently
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..config import AppConfig, LLM_AVAILABLE
from ..contract import Category, Enrichment, Importance, NewsItem
from .llm_spec import to_spec

BATCH_SIZE = 8


class LabelItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    news_id: str
    category: Category
    importance: Importance
    story_key: str = Field(min_length=1, max_length=120)
    confidence: float = Field(default=0.5, ge=0, le=1)

    @field_validator("category")
    @classmethod
    def forbid_unclassified(cls, value: Category) -> Category:
        if value == Category.unclassified:
            raise ValueError("category 不能是 unclassified")
        return value


class LabelBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LabelItem]


LABEL_SPEC = to_spec(LabelBatch)

IMPORTANCE_RUBRIC = {
    "very_high": "头部模型发布、重大技术突破、超大额融资、行业格局变化",
    "high": "重要产品/研究、知名公司融资、关键政策",
    "medium": "常规版本更新、中小融资、行业动态",
    "low": "小版本、边缘公司、常规合作",
    "very_low": "传闻、观点、SEO 稿、重复转载",
}


@dataclass
class EnrichResult:
    labels: dict[str, Enrichment] = field(default_factory=dict)
    fallback: int = 0
    errors: list[str] = field(default_factory=list)


def _prompt(config: AppConfig) -> str:
    categories = "\n".join(
        f"- {category.value}：{config.categories.names[category]}，{config.categories.descriptions[category]}"
        for category in config.categories.order
    )
    importance = "\n".join(
        f"- {key}（{config.categories.importance_scores[Importance(key)]} 分）：{text}"
        for key, text in IMPORTANCE_RUBRIC.items()
    )
    return f"""你是一名科技新闻编辑。请给每条新闻打标签，只输出 JSON，不解释。

分类（必须且只能选一个）：
{categories}

重要性（五档）：
{importance}

story_key 规则：
- 同一事件、不同来源、不同语言，返回同一个短 slug；
- 不同事件必须不同 key，即使都关于同一家公司；
- 用英文小写 slug，例如 openai-gpt52-release；
- 每条都必须有 story_key。

要求：
- 输入的每个 news_id 必须恰好出现一次，不能漏、不能多、不能改 ID；
- category 不能是 unclassified；
- confidence 输出 0–1 的小数，表示你对分类和 story_key 的确定程度；不确定时给低分；
- 摘要只用于判断，不要复述全文。
"""


def make_story_key(title: str) -> str:
    # 只取有字母的 token，避免中文标题里的“30/40”被当成 story_key
    tokens = re.findall(r"[a-zA-Z][a-zA-Z0-9]*", title.lower())
    if tokens:
        return "-".join(tokens[:6])
    return "story-" + hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]


def fallback_label(item: NewsItem, config: AppConfig) -> Enrichment:
    text = f"{item.raw_title} {item.raw_summary or ''} {item.content_text or ''}".lower()

    def has(words: tuple[str, ...]) -> bool:
        return any(word.lower() in text for word in words)

    if has(("融资", "投资", "并购", "收购", "ipo", "估值", "funding", "series", "acquisition", "valuation")):
        category = Category.software_investment
    elif has(("芯片", "gpu", "服务器", "硬件", "算力", "chip", "semiconductor", "server")):
        category = Category.hardware_tech
    elif has(("医院", "银行", "医疗", "金融", "教育", "制造", "合规", "分诊", "health", "bank", "hospital")):
        category = Category.llm_industry
    elif has(("市场", "财报", "营收", "增长", "份额", "政策", "监管", "market", "revenue", "earnings", "policy")):
        category = Category.software_market
    elif has(("agent", "智能体", "sdk", "langgraph")):
        category = Category.llm_agent
    elif has(("模型", "gpt", "gemini", "claude", "llama", "benchmark", "推理", "model")):
        category = Category.llm_model
    elif has(("语言", "框架", "数据库", "开源", "rust", "postgresql", "编译器", "云原生", "database", "framework")):
        category = Category.software_tech
    else:
        category = Category.other

    if has(("下一代", "2 倍", "2倍", "突破", "重磅", "very high")):
        importance = Importance.very_high
    elif has(("发布", "融资", "收购", "并购", "release", "raises", "acquisition")):
        importance = Importance.high
    elif has(("报告", "增速放缓", "常规", "更新", "report")):
        importance = Importance.low
    else:
        importance = Importance.medium

    return Enrichment(
        news_id=item.news_id,
        category=category,
        importance=importance,
        story_key=make_story_key(item.raw_title),
        confidence=0.3,
    )


def _payload(items: list[NewsItem]) -> str:
    rows = [
        {
            "news_id": item.news_id,
            "title": item.raw_title,
            "source": item.source_name,
            "published_at": item.published_at.isoformat() if item.published_at else None,
            "summary": (item.raw_summary or item.content_text or "")[:300],
        }
        for item in items
    ]
    return json.dumps(rows, ensure_ascii=False)


def _call_batch(items: list[NewsItem], config: AppConfig) -> LabelBatch | None:
    expected = {item.news_id for item in items}

    def guard(data, context=None):
        try:
            batch = LabelBatch.model_validate(data)
        except ValidationError as exc:
            return {"ok": False, "reason": str(exc)[:300]}
        got = {row.news_id for row in batch.items}
        if got != expected:
            return {"ok": False, "reason": f"news_id 集合不一致，缺失 {expected - got}，多出 {got - expected}"}
        return {"ok": True}

    agent = (
        Agently.create_agent()
        .system("你是严谨的科技新闻编辑，只输出 JSON。")
        .input(_payload(items))
        .instruct(_prompt(config))
        .output(LABEL_SPEC, format="json")
    )
    try:
        data = agent.start(
            ensure_keys=["items"],
            validate_handler=guard,
            max_retries=1,
            raise_ensure_failure=False,
        )
        return LabelBatch.model_validate(data)
    except Exception:
        return None


async def enrich_items(
    items: list[NewsItem],
    config: AppConfig,
    use_llm: bool = True,
) -> EnrichResult:
    result = EnrichResult()
    batches = [items[i : i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]

    async def one(batch: list[NewsItem]):
        if not (use_llm and LLM_AVAILABLE):
            return None
        return await asyncio.to_thread(_call_batch, batch, config)

    sem = asyncio.Semaphore(2)

    async def guarded(batch):
        async with sem:
            try:
                return await one(batch)
            except Exception as exc:
                return exc

    outcomes = await asyncio.gather(*(guarded(batch) for batch in batches))
    for batch, outcome in zip(batches, outcomes):
        if isinstance(outcome, LabelBatch):
            for row in outcome.items:
                result.labels[row.news_id] = Enrichment(
                    news_id=row.news_id,
                    category=row.category,
                    importance=row.importance,
                    story_key=row.story_key,
                    confidence=row.confidence,
                )
        else:
            result.errors.append(str(outcome)[:200] if outcome else "LLM 未启用")
            for item in batch:
                result.labels[item.news_id] = fallback_label(item, config)
                result.fallback += 1

    for item in items:
        if item.news_id not in result.labels:
            result.labels[item.news_id] = fallback_label(item, config)
            result.fallback += 1
    return result
