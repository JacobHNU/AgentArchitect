"""科技新闻简报 CLI。

用法：
    python -m src.code.news_briefing.main --demo
    python -m src.code.news_briefing.main --live
    python -m src.code.news_briefing.main --demo --no-llm
    python -m src.code.news_briefing.main --demo --review
    python -m src.code.news_briefing.main --demo --review-queue
    python -m src.code.news_briefing.main --resume-review outputs/review/checkpoint_YYYY-MM-DD.json --decisions outputs/review/decisions_YYYY-MM-DD.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from .config import AppConfig, load_config
from .pipeline.orchestrator import resume_pipeline, run_pipeline
from .pipeline.render import render_md, render_txt


def _override(config: AppConfig, out_dir: str, review_threshold: float | None) -> AppConfig:
    output = config.output
    if not out_dir and review_threshold is None:
        return config
    new_output = output.__class__(
        window_hours=output.window_hours,
        candidate_limit=output.candidate_limit,
        concurrency=output.concurrency,
        max_summary_attempts=output.max_summary_attempts,
        summary_max_chars=output.summary_max_chars,
        title_max_chars=output.title_max_chars,
        out_dir=Path(out_dir).resolve() if out_dir else output.out_dir,
        review_threshold=review_threshold if review_threshold is not None else output.review_threshold,
        review_dir=output.review_dir,
    )
    return config.__class__(sources=config.sources, categories=config.categories, output=new_output)


def main() -> None:
    parser = argparse.ArgumentParser(description="科技新闻简报生成器")
    parser.add_argument("--demo", action="store_true", help="使用本地 fixture，离线可跑")
    parser.add_argument("--live", action="store_true", help="抓取 config/sources.yaml 中启用的源")
    parser.add_argument("--no-llm", action="store_true", help="跳过 LLM，使用规则降级")
    parser.add_argument("--out-dir", default="", help="覆盖输出目录")
    parser.add_argument("--review", action="store_true", help="在标注后逐条人工确认")
    parser.add_argument("--review-queue", action="store_true", help="写出 checkpoint 和 decisions 模板，暂停等待恢复")
    parser.add_argument("--resume-review", default="", help="从 checkpoint 恢复")
    parser.add_argument("--decisions", default="", help="恢复时使用的 decisions JSON")
    parser.add_argument("--review-threshold", type=float, default=None, help="低置信度送审阈值，默认取配置")
    parser.add_argument("--review-all", action="store_true", help="所有条目都送审")
    args = parser.parse_args()

    config = _override(load_config(), args.out_dir, args.review_threshold)

    if args.resume_review:
        if not args.decisions:
            parser.error("--resume-review 需要同时提供 --decisions")
        result = asyncio.run(
            resume_pipeline(
                config,
                Path(args.resume_review),
                Path(args.decisions),
                use_llm=not args.no_llm,
            )
        )
    else:
        review_mode = "interactive" if args.review else ("queue" if args.review_queue else "none")
        mode = "demo" if args.demo or not args.live else "live"
        result = asyncio.run(
            run_pipeline(
                config,
                mode=mode,
                use_llm=not args.no_llm,
                review_mode=review_mode,
                review_all=args.review_all,
            )
        )

    print(json.dumps(result.stats, ensure_ascii=False, indent=2))
    review_stats = result.stats.get("review") or {}
    if result.stats.get("review_mode") in {"interactive", "queue"} and review_stats.get("pending") == 0:
        print(
            f"\n[review] 没有条目低于阈值 {config.output.review_threshold:.2f}，未触发人工确认。\n"
            "         需要逐条确认请加 --review-all，或用 --review-threshold 提高阈值。"
        )
    if result.status == "paused":
        print("\n--- 已暂停，等待人工确认 ---")
        for kind, path in result.paths.items():
            print(f"  {kind}: {path}")
        print(
            "\n下一步：编辑 decisions JSON 后运行\n"
            f"  python -m src.code.news_briefing.main --resume-review {result.paths['checkpoint']} "
            f"--decisions {result.paths['decisions']}"
        )
        return

    print("\n--- txt preview ---\n")
    print(render_txt(result.briefing)[:1200])
    print("\n--- md preview ---\n")
    print(render_md(result.briefing)[:1600])
    print("\nfiles:")
    for kind, path in result.paths.items():
        print(f"  {kind}: {path}")


if __name__ == "__main__":
    main()
