"""E11：换模型评测 harness。

同一组 golden case，分别跑不同模型，比较：

- 成功率（是否得到合法 final）；
- 平均步数；
- 引用违规次数。

当前用 `ScriptedModel` 模拟“强/弱模型”，验证评测口径和阈值判断；
真实模型评测只需要把 factory 换成 Agently 适配器。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable

from .contracts import ActionProposal
from .dispatcher import Dispatcher
from .loop import run_loop
from .model import ModelAdapter


@dataclass
class GoldenCase:
    name: str
    goal: str
    proposals: list[ActionProposal]
    max_steps: int = 6
    require_citations: bool = True


@dataclass
class CaseResult:
    name: str
    status: str
    steps: int
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.status == "final"

    @property
    def citation_violation(self) -> bool:
        return bool(self.error and "citation" in self.error)


@dataclass
class EvalReport:
    model_name: str
    results: list[CaseResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passes(self) -> int:
        return sum(1 for result in self.results if result.passed)

    @property
    def success_rate(self) -> float:
        if not self.total:
            return 0.0
        return self.passes / self.total

    @property
    def avg_steps(self) -> float:
        if not self.total:
            return 0.0
        return sum(result.steps for result in self.results) / self.total

    @property
    def citation_violations(self) -> int:
        return sum(1 for result in self.results if result.citation_violation)

    def to_dict(self) -> dict:
        return {
            "model": self.model_name,
            "total": self.total,
            "passes": self.passes,
            "success_rate": round(self.success_rate, 3),
            "avg_steps": round(self.avg_steps, 2),
            "citation_violations": self.citation_violations,
            "cases": [
                {
                    "name": result.name,
                    "status": result.status,
                    "steps": result.steps,
                    "error": result.error,
                }
                for result in self.results
            ],
        }


def evaluate_case(case: GoldenCase, model: ModelAdapter, dispatcher: Dispatcher) -> CaseResult:
    state = asyncio.run(
        run_loop(
            case.goal,
            model,
            dispatcher,
            max_steps=case.max_steps,
            require_citations=case.require_citations,
        )
    )
    return CaseResult(name=case.name, status=state.status, steps=state.step, error=state.error)


def evaluate(
    model_name: str,
    cases: list[GoldenCase],
    model_factory: Callable[[GoldenCase], ModelAdapter],
    dispatcher_factory: Callable[[], Dispatcher],
) -> EvalReport:
    results = [
        evaluate_case(case, model_factory(case), dispatcher_factory()) for case in cases
    ]
    return EvalReport(model_name=model_name, results=results)


def compare_reports(strong: EvalReport, weak: EvalReport, min_success_delta: float = 0.0) -> dict:
    delta = strong.success_rate - weak.success_rate
    return {
        "strong": strong.to_dict(),
        "weak": weak.to_dict(),
        "success_delta": round(delta, 3),
        "strong_not_worse": delta >= min_success_delta,
        "winner": (
            strong.model_name
            if delta > 0
            else weak.model_name
            if delta < 0
            else "tie"
        ),
    }
