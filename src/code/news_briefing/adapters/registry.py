"""Adapter 注册表。新增数据源只改这里和 sources.yaml。"""

from __future__ import annotations

from ..config import AppConfig, SourceConfig
from .base import NewsAdapter
from .demo import DemoAdapter
from .hackernews import HackerNewsAdapter
from .rss import RSSAdapter


def build_adapters(config: AppConfig, mode: str = "live") -> list[NewsAdapter]:
    if mode == "demo":
        source = next(
            (s for s in config.sources if s.source_id == "demo"),
            SourceConfig("demo", "Demo 科技源", "demo", None, True, 20, 1),
        )
        return [DemoAdapter(source)]

    adapters: list[NewsAdapter] = []
    for source in config.sources:
        if not source.enabled or source.type == "demo":
            continue
        if source.type == "rss":
            adapters.append(RSSAdapter(source))
        elif source.type == "hackernews":
            adapters.append(HackerNewsAdapter(source))

    if not adapters:
        raise RuntimeError("没有启用的数据源；请检查 config/sources.yaml，或使用 --demo")
    return adapters
