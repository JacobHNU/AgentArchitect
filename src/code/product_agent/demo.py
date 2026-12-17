"""真实运行入口：从用户需求到产品设计文档（第 0 章案例）。

用法（在仓库根目录）：

    python -m src.code.product_agent.demo               # 拆解生成（九步链路，默认）
    python -m src.code.product_agent.demo --mode once   # 第 1 章基线（一次请求）
    python -m src.code.product_agent.demo --mode compare  # 两种都跑，打印逐部分字数对比

文档写入 ``outputs/product_agent/``（不入库）。
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from src.code.research_agent.llm import LLM_AVAILABLE, MODEL, PROVIDER

from .assemble import consistency_issues, to_markdown
from .case import DEFAULT_TITLE, MEETING_ASSISTANT_BRIEF
from .contracts import SECTION_KEYS, SECTION_TITLES
from .generate import generate_once
from .pipeline import run_pipeline
from .plan import make_plan
from .routing import emphasis_for, recognize_intent

OUT_DIR = Path("outputs/product_agent")

# §3.2：信号不足时的默认输入——预期路由到 full（低侧重的完整方案）
DEFAULT_ASK = "帮我把这个产品的方案整理出来，先看看整体思路。"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _section_lengths(plan) -> dict[str, int]:
    return {s.key: len(s.content) for s in plan.sections}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="需求 →（意图识别）→（Plan）→ 产品设计文档（第 12 课第 1–4 章）")
    parser.add_argument("--mode", choices=["split", "once", "compare", "plan"], default="split")
    parser.add_argument("--engine", choices=["flow", "loop"], default="flow",
                        help="行动项循环引擎：flow=Agently TriggerFlow（默认），loop=顺序循环")
    parser.add_argument("--ask", default=DEFAULT_ASK,
                        help="用户输入——Routing 据此判断讨论模式（§3.2）")
    args = parser.parse_args(argv)

    if not LLM_AVAILABLE:
        print("未配置真实模型：请在 .env 设置 AGENT_PROVIDER 对应变量后重试")
        return 1
    print(f"provider={PROVIDER} model={MODEL}")

    brief = MEETING_ASSISTANT_BRIEF
    ts = time.strftime("%Y%m%d_%H%M%S")
    once_lengths: dict[str, int] = {}
    split_lengths: dict[str, int] = {}

    if args.mode in ("once", "compare"):
        print("\n=== 第 1 章基线：一次请求生成完整产品计划 ===")
        t0 = time.perf_counter()
        plan = generate_once(brief, title=DEFAULT_TITLE)
        print(f"耗时 {int((time.perf_counter() - t0) * 1000)} ms")
        once_lengths = _section_lengths(plan)
        path = _write(OUT_DIR / f"{ts}_一次生成.md", to_markdown(plan))
        print(f"已写出 {path}")
        for key, n in once_lengths.items():
            print(f"  {key}: {n} 字")

    if args.mode in ("split", "compare"):
        print("\n=== 第 3 章 Routing：意图识别 ===")
        print(f"用户输入: {args.ask}")
        decision = recognize_intent(args.ask, case_text=brief.background)
        print(f"  mode={decision.mode}  confidence={decision.confidence}")
        print(f"  reason={decision.reason}")
        keys = emphasis_for(decision.mode)
        print(f"  侧重部分: {'、'.join(keys) if keys else '（无——按完整方案处理）'}")

        print("\n=== 第 2 章九步链路：拆解 → 循环生成 → 组装 ===")
        run = run_pipeline(brief, title=DEFAULT_TITLE, decision=decision, engine=args.engine)
        for state in run.states.values():
            tail = f" {state.error}" if state.error else ""
            print(f"  {state.id} {state.status} attempts={state.attempts} "
                  f"{state.duration_ms}ms{tail}")
        print(f"循环总耗时 {run.duration_ms} ms")
        if run.plan is None:
            print("存在 blocked 行动项，未组装（缺口可见，不伪装完成）")
            return 2
        issues = consistency_issues(run.plan)
        for issue in issues:
            print(f"  [一致性] {issue}")
        split_lengths = _section_lengths(run.plan)
        path = _write(OUT_DIR / f"{ts}_拆解生成.md", run.document)
        print(f"已写出 {path}")
        for key, n in split_lengths.items():
            print(f"  {key}: {n} 字")

    if args.mode == "plan":
        print(f"\n用户输入: {args.ask}")
        decision = recognize_intent(args.ask, case_text=brief.background)
        print(f"路由: mode={decision.mode}  confidence={decision.confidence}\n")

        plan = make_plan(brief, user_text=args.ask, decision=decision)
        print("=== §4.1 Plan 文书（先停在计划，不立即执行）===")
        print(f"  本次目标: {plan.goal}")
        print(f"  讨论重点: {plan.mode}")
        print("  覆盖部分:", "、".join(SECTION_TITLES[k] for k in plan.order))
        pending = [SECTION_TITLES[k] for k in SECTION_KEYS if k not in plan.sections]
        print("  暂不展开:", "、".join(pending) or "（无——完整方案）")
        for q in plan.questions:
            print(f"  需要确认: {q}")
        print(f"  交付形式: {plan.deliverable}")
        print("  验收标准:")
        for a in plan.acceptance:
            print(f"    - {a}")

        print("\n=== 按 Plan 执行（只生成覆盖部分）===")
        run = run_pipeline(brief, title=DEFAULT_TITLE, decision=decision, plan=plan, engine=args.engine)
        for state in run.states.values():
            tail = f" {state.error}" if state.error else ""
            print(f"  {state.id} {state.status} attempts={state.attempts} "
                  f"{state.duration_ms}ms{tail}")
        if run.delivery is None:
            print("存在 blocked 行动项，未组装（缺口可见，不伪装完成）")
            return 2
        delivery = run.delivery
        path = _write(OUT_DIR / f"{ts}_计划交付.md", run.document)
        print(f"\n已写出 {path}")
        print("  覆盖:", "、".join(s.title for s in delivery.sections))
        print("  暂不展开:", "、".join(SECTION_TITLES[k] for k in delivery.pending) or "（无）")
        print("  正文字数:", {s.key: len(s.content) for s in delivery.sections})
        return 0

    if args.mode == "compare" and once_lengths and split_lengths:
        print("\n=== 逐部分正文字数对比（一次生成 vs 拆解生成） ===")
        total_once = total_split = 0
        for key in once_lengths:
            a, b = once_lengths[key], split_lengths.get(key, 0)
            total_once, total_split = total_once + a, total_split + b
            print(f"  {key:<16} 一次 {a:>5} 字 | 拆解 {b:>5} 字")
        print(f"  {'合计':<16} 一次 {total_once:>5} 字 | 拆解 {total_split:>5} 字")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
