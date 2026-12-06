"""新闻简报配置。

目的：把源列表、类别顺序、重要性映射、配额和输出参数从代码里拿出来。
功能：
- 加载 .env 与 Agently 设置
- 加载 categories.yaml / sources.yaml / output.yaml
- 提供强类型的 AppConfig
使用方式：
    from src.code.news_briefing.config import load_config

    cfg = load_config()
    cfg.categories.order
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from agently import Agently
from dotenv import load_dotenv

from .contract import Category, Importance

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = Path(__file__).resolve().parents[3]

load_dotenv(
    next(
        (p / ".env" for p in (Path.cwd(), *Path.cwd().parents) if (p / ".env").exists()),
        PROJECT_ROOT / ".env",
    ),
    override=True,
)

PROVIDER = os.getenv("AGENT_PROVIDER", "openai").strip().lower()
API_KEY = os.getenv(f"{PROVIDER.upper()}_API_KEY", "").strip()
BASE_URL = (
    os.getenv("AGENT_BASE_URL") or os.getenv(f"{PROVIDER.upper()}_BASE_URL") or ""
).strip() or None
MODEL = (os.getenv("AGENT_MODEL") or os.getenv(f"{PROVIDER.upper()}_MODEL") or "").strip()
LLM_AVAILABLE = bool(API_KEY and MODEL)

if LLM_AVAILABLE:
    Agently.set_settings(
        "OpenAICompatible",
        {"base_url": BASE_URL, "api_key": API_KEY, "model": MODEL},
    )


@dataclass(frozen=True)
class SourceConfig:
    source_id: str
    name: str
    type: str
    url: str | None
    enabled: bool
    limit: int
    priority: int


@dataclass(frozen=True)
class CategoryConfig:
    order: list[Category]
    names: dict[Category, str]
    descriptions: dict[Category, str]
    importance_scores: dict[Importance, int]
    total_items: int
    per_category: int
    per_source: int


@dataclass(frozen=True)
class OutputConfig:
    window_hours: int
    candidate_limit: int
    concurrency: int
    max_summary_attempts: int
    summary_max_chars: int
    title_max_chars: int
    out_dir: Path
    review_threshold: float
    review_dir: Path


@dataclass(frozen=True)
class AppConfig:
    sources: list[SourceConfig]
    categories: CategoryConfig
    output: OutputConfig


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"缺少配置文件: {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_config(base_dir: Path | None = None) -> AppConfig:
    root = base_dir or BASE_DIR
    categories_raw = _read_yaml(root / "config" / "categories.yaml")
    sources_raw = _read_yaml(root / "config" / "sources.yaml")
    output_raw = _read_yaml(root / "config" / "output.yaml")

    order: list[Category] = []
    names: dict[Category, str] = {}
    descriptions: dict[Category, str] = {}
    for entry in categories_raw.get("categories", []):
        category = Category(entry["id"])
        if category == Category.unclassified:
            continue
        order.append(category)
        names[category] = entry["name"]
        descriptions[category] = entry.get("description", "")

    scores = {
        Importance(key): int(value)
        for key, value in categories_raw.get("importance", {}).items()
    }
    if not scores:
        scores = {
            Importance.very_high: 5,
            Importance.high: 4,
            Importance.medium: 3,
            Importance.low: 2,
            Importance.very_low: 1,
        }

    limits = categories_raw.get("limits", {})
    categories = CategoryConfig(
        order=order,
        names=names,
        descriptions=descriptions,
        importance_scores=scores,
        total_items=int(limits.get("total_items", 12)),
        per_category=int(limits.get("per_category", 5)),
        per_source=int(limits.get("per_source", 3)),
    )

    sources = [
        SourceConfig(
            source_id=entry["id"],
            name=entry.get("name", entry["id"]),
            type=entry.get("type", "rss"),
            url=entry.get("url"),
            enabled=bool(entry.get("enabled", True)),
            limit=int(entry.get("limit", 20)),
            priority=int(entry.get("priority", 100)),
        )
        for entry in sources_raw.get("sources", [])
    ]

    output = OutputConfig(
        window_hours=int(output_raw.get("window_hours", 24)),
        candidate_limit=int(output_raw.get("candidate_limit", 40)),
        concurrency=int(output_raw.get("concurrency", 3)),
        max_summary_attempts=int(output_raw.get("max_summary_attempts", 2)),
        summary_max_chars=int(output_raw.get("summary_max_chars", 120)),
        title_max_chars=int(output_raw.get("title_max_chars", 30)),
        out_dir=(PROJECT_ROOT / output_raw.get("out_dir", "outputs")).resolve(),
        review_threshold=float(output_raw.get("review_threshold", 0.7)),
        review_dir=(PROJECT_ROOT / output_raw.get("review_dir", "outputs/review")).resolve(),
    )
    return AppConfig(sources=sources, categories=categories, output=output)
