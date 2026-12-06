"""编排整条新闻简报流水线，并支持人工确认的暂停/恢复。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..adapters.registry import build_adapters
from ..config import AppConfig
from ..contract import Briefing
from .dedupe import select_representatives
from .enrich import enrich_items
from .ingest import ingest
from .rank import sort_items, trim_items
from .render import build_briefing, write_outputs
from .review import (
    ReviewCheckpoint,
    apply_decisions,
    interactive_review,
    load_checkpoint,
    read_decisions,
    select_review_items,
    write_checkpoint,
    write_decisions_template,
    write_review_log,
)
from .summarize import summarize_items


@dataclass
class RunResult:
    briefing: Briefing | None
    stats: dict = field(default_factory=dict)
    paths: dict[str, Path] = field(default_factory=dict)
    status: str = "completed"


async def _finish(
    config: AppConfig,
    items,
    labels,
    stats: dict,
    started: float,
    use_llm: bool,
) -> RunResult:
    selected, semantic_dropped, clusters = select_representatives(items, labels, config)
    ordered = sort_items(selected, config)
    trimmed = trim_items(ordered, config)
    summaries = await summarize_items(trimmed.items, config, use_llm=use_llm)
    briefing = build_briefing(trimmed.items, summaries, config)
    paths = write_outputs(briefing, config)

    stats.update(
        {
            "clusters": clusters,
            "semantic_duplicates": semantic_dropped,
            "selected": len(ordered),
            "trimmed": len(trimmed.items),
            "summary_fallback": summaries.fallback,
            "items": briefing.item_count,
            "per_category": trimmed.per_category,
            "per_source": trimmed.per_source,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }
    )
    return RunResult(briefing=briefing, stats=stats, paths=paths, status="completed")


async def run_pipeline(
    config: AppConfig,
    mode: str = "demo",
    use_llm: bool = True,
    review_mode: str = "none",
    review_all: bool = False,
) -> RunResult:
    if review_mode not in {"none", "interactive", "queue"}:
        raise ValueError("review_mode 必须是 none / interactive / queue")

    started = time.perf_counter()
    adapters = build_adapters(config, mode=mode)
    ingested = await ingest(adapters, config)
    enriched = await enrich_items(ingested.items, config, use_llm=use_llm)

    stats = {
        "mode": mode,
        "use_llm": use_llm,
        "review_mode": review_mode,
        "sources": len(adapters),
        "fetched": sum(report.count for report in ingested.reports),
        "fetch_errors": sum(1 for report in ingested.reports if report.error),
        "rule_duplicates": ingested.duplicates,
        "filtered": ingested.filtered,
        "candidates": len(ingested.items),
        "label_fallback": enriched.fallback,
        "fetch_reports": [
            {
                "source_id": report.source_id,
                "count": report.count,
                "error": report.error,
                "elapsed_ms": report.elapsed_ms,
            }
            for report in ingested.reports
        ],
    }

    pending = select_review_items(
        ingested.items,
        enriched.labels,
        threshold=config.output.review_threshold,
        review_all=review_all,
    )
    if review_mode != "none" and not pending:
        stats["review"] = {
            "pending": 0,
            "reason": f"没有 confidence < {config.output.review_threshold} 的条目",
        }

    if review_mode != "none" and pending:
        if review_mode == "interactive":
            decisions = await asyncio.to_thread(interactive_review, pending, config)
            applied = apply_decisions(ingested.items, enriched.labels, decisions, config)
            stats["review"] = applied.stats
            date = datetime.now().astimezone().date().isoformat()
            write_review_log(config.output.review_dir / f"review_log_{date}.jsonl", decisions)
            items = [item for item in ingested.items if item.news_id not in applied.rejected]
            return await _finish(config, items, applied.labels, stats, started, use_llm)

        # queue：写出 checkpoint 和 decisions 模板，等待人工填完后恢复
        date = datetime.now().astimezone().date().isoformat()
        checkpoint_path = config.output.review_dir / f"checkpoint_{date}.json"
        decisions_path = config.output.review_dir / f"decisions_{date}.json"
        stats["review"] = {"pending": len(pending), "checkpoint": str(checkpoint_path)}
        stats["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        write_checkpoint(
            checkpoint_path,
            ReviewCheckpoint(
                created_at=datetime.now().astimezone().isoformat(),
                threshold=config.output.review_threshold,
                stats=stats,
                items=ingested.items,
                labels=enriched.labels,
                pending=[review.item.news_id for review in pending],
            ),
        )
        write_decisions_template(decisions_path, pending)
        return RunResult(
            briefing=None,
            stats=stats,
            paths={"checkpoint": checkpoint_path, "decisions": decisions_path},
            status="paused",
        )

    return await _finish(config, ingested.items, enriched.labels, stats, started, use_llm)


async def resume_pipeline(
    config: AppConfig,
    checkpoint_path: Path,
    decisions_path: Path,
    use_llm: bool = True,
) -> RunResult:
    started = time.perf_counter()
    checkpoint = load_checkpoint(checkpoint_path)
    decisions = read_decisions(decisions_path)
    applied = apply_decisions(checkpoint.items, checkpoint.labels, decisions, config)
    items = [item for item in checkpoint.items if item.news_id not in applied.rejected]

    stats = dict(checkpoint.stats)
    stats["review"] = applied.stats
    stats["paused_elapsed_ms"] = checkpoint.stats.get("elapsed_ms")
    stats["resumed_at"] = datetime.now().astimezone().isoformat()
    return await _finish(config, items, applied.labels, stats, started, use_llm)
