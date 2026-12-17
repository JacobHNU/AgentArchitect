"""TriggerFlow 执行引擎：行动项循环的 Agently 编排版（§2.5 的双后端之一）。

与 ``generate.run_items``（顺序循环，参考实现）**同一契约**：
入参一致、返回同为 ``PipelineRunResult``、状态语义一致
（pending/running/done/blocked、单任务重试、失败隔离、上游只传摘要）。
``pipeline.run_pipeline`` 默认走本引擎（``engine="flow"``），
``engine="loop"`` 时退回顺序循环——对应第 04 课"同一流水线、两种编排后端"。

Agently TriggerFlow 的用法与第 04 课 ``triggerflow_job_pipeline`` 同款：
命名事件推进 + ``data.set_state`` 共享运行上下文 + ``async_emit`` 分支/循环。

事件图：

    START → schedule ⇄ {id}_go → {id}_settled → schedule … → items_settled

调度器规则（与顺序循环逐条对齐）：

1. 按拓扑序找第一个 pending 且依赖已完成的行动项 → 标记 running → 发 `{id}_go`；
2. 第一个未完成项依赖不齐 → 标记 blocked（上游未完成），继续调度下一项；
3. `{id}_go` 请求失败：attempts < 上限 → 重发 `{id}_go`；耗尽 → blocked；
4. 全部 done/blocked 且无 running → `items_settled` → 汇总返回。

同步模型调用经 ``asyncio.to_thread`` 进线程（04 课同款），
本调度器每拍只派发一个行动项，串行依赖下等价于顺序执行。
"""

from __future__ import annotations

import asyncio
import time

from agently import TriggerFlow

from .contracts import (
    ActionItem,
    ItemState,
    PipelineRunResult,
    RequirementBrief,
)
from .model import ModelOutputError, ModelRequestError, SectionGenerator


def _states_of(data) -> dict:
    return data.get_state("states") or {}


def _set_state(data, key, value) -> None:
    states = _states_of(data)
    states[key] = value
    data.set_state("states", states)


async def start_step(data) -> None:
    """装载运行上下文（value 即 run_items 的全部入参打包）。"""
    ctx = data.value
    data.set_state("brief_text", ctx["brief_text"])
    data.set_state("title", ctx["title"])
    data.set_state("emphasis", ctx.get("emphasis"))
    data.set_state("generator", ctx["generator"])
    data.set_state("max_retries", ctx["max_retries"])
    data.set_state("items", ctx["items"])            # list[dict]（拓扑序）
    data.set_state("rerun_ids", set(ctx["rerun_ids"]))
    data.set_state("results", dict(ctx.get("results") or {}))
    data.set_state("summaries", dict(ctx.get("summaries") or {}))
    states = {}
    for item in ctx["items"]:
        old = (ctx.get("prev_states") or {}).get(item["id"])
        if old is not None and old.get("status") == "done" and item["id"] not in ctx["rerun_ids"]:
            states[item["id"]] = {"status": "done", "attempts": old.get("attempts", 0),
                                  "duration_ms": old.get("duration_ms", 0), "error": ""}
        else:
            states[item["id"]] = {"status": "pending", "attempts": 0, "duration_ms": 0, "error": ""}
    data.set_state("states", states)
    data.set_state("running", None)
    # 被重跑行动项的旧产物先清掉，避免新旧混存
    results = data.get_state("results")
    summaries = data.get_state("summaries")
    for item in ctx["items"]:
        if item["id"] in ctx["rerun_ids"]:
            for key in item["sections"]:
                results.pop(key, None)
                summaries.pop(key, None)
    data.set_state("results", results)
    data.set_state("summaries", summaries)
    data.set_state("t0", time.perf_counter())
    await data.async_emit("schedule")


async def schedule_step(data) -> None:
    """调度器：派发下一个可执行项，或传播 blocked，或收口。"""
    if data.get_state("running"):
        return  # 有在跑的，等它 settle
    states = _states_of(data)
    items = data.get_state("items") or []
    for item in items:
        state = states.get(item["id"]) or {}
        if state.get("status") in ("done", "blocked"):
            continue
        pending_deps = [
            dep for dep in item["depends_on"]
            if dep not in states or states[dep].get("status") != "done"
        ]
        if pending_deps:
            state.update(status="blocked", error="上游未完成: " + ",".join(pending_deps))
            _set_state(data, item["id"], state)
            continue  # 失败隔离：blocked 不请求，继续调度后面的
        # 可执行：只传上游摘要（§2.4），逐项透传侧重
        summaries = data.get_state("summaries") or {}
        upstream = {
            key: summaries[key]
            for dep in item["depends_on"]
            for key in [s for s in _sections_of(data, dep)] if key in summaries
        }
        data.set_state("upstream", upstream)
        state.update(status="running", attempts=state.get("attempts", 0))
        _set_state(data, item["id"], state)
        data.set_state("running", item["id"])
        data.set_state("item_t0", time.perf_counter())
        await data.async_emit(f"{item['id']}_go", item)
        return
    if all((states.get(i["id"]) or {}).get("status") in ("done", "blocked") for i in items):
        await data.async_emit("items_settled")


def _sections_of(data, item_id: str) -> list[str]:
    for item in data.get_state("items") or []:
        if item["id"] == item_id:
            return item["sections"]
    return []


async def generate_step(data) -> None:
    """单行动项生成：attempts 计数、重发即重试、耗尽转 blocked。"""
    item = data.value
    item_id = item["id"]
    states = _states_of(data)
    state = states.get(item_id) or {}
    state["attempts"] = state.get("attempts", 0) + 1
    _set_state(data, item_id, state)

    generator: SectionGenerator = data.get_state("generator")
    try:
        parts = await asyncio.to_thread(
            generator.request_sections,
            _to_action_item(item),
            data.get_state("brief_text"),
            data.get_state("upstream") or {},
            data.get_state("emphasis"),
        )
    except (ModelOutputError, ModelRequestError) as exc:
        if state["attempts"] < data.get_state("max_retries"):
            await data.async_emit(f"{item_id}_go", item)  # 重发即重试
            return
        state.update(status="blocked", error=f"{type(exc).__name__}: {str(exc)[:200]}")
        _set_state(data, item_id, state)
        await data.async_emit(f"{item_id}_settled", item)
        return

    state.update(status="done", error="",
                 duration_ms=int((time.perf_counter() - data.get_state("item_t0")) * 1000))
    _set_state(data, item_id, state)
    results = data.get_state("results")
    summaries = data.get_state("summaries")
    for key, draft in parts.items():
        results[key] = draft.content.strip()
        summaries[key] = draft.summary.strip()
    data.set_state("results", results)
    data.set_state("summaries", summaries)
    await data.async_emit(f"{item_id}_settled", item)


async def settled_step(data) -> None:
    item = data.value
    if data.get_state("running") == item["id"]:
        data.set_state("running", None)
    await data.async_emit("schedule")


async def finalize_step(data) -> None:
    states = _states_of(data)
    result = PipelineRunResult(title=data.get_state("title"))
    result.results = dict(data.get_state("results") or {})
    result.summaries = dict(data.get_state("summaries") or {})
    for item in data.get_state("items") or []:
        state = states.get(item["id"]) or {}
        result.states[item["id"]] = ItemState(
            id=item["id"],
            status=state.get("status", "pending"),
            attempts=state.get("attempts", 0),
            error=state.get("error", ""),
            duration_ms=state.get("duration_ms", 0),
        )
    result.duration_ms = int((time.perf_counter() - data.get_state("t0")) * 1000)
    data.set_result({"result": result})


def _to_action_item(item: dict) -> ActionItem:
    return ActionItem.model_validate(item)


def build_flow() -> TriggerFlow:
    flow = TriggerFlow(name="product-agent-item-loop")
    flow.when("START").to(start_step)  # async_start 的默认入口事件（04 课同款）
    flow.when("schedule").to(schedule_step)
    flow.when("items_settled").to(finalize_step)
    # 动态事件 {id}_go / {id}_settled：注册一个通配分发（按出现的行动项动态绑定）
    for item_id in ("T1", "T2", "T3", "T4"):
        flow.when(f"{item_id}_go").to(generate_step)
        flow.when(f"{item_id}_settled").to(settled_step)
    return flow


async def run_items_flow(
    brief: RequirementBrief,
    items: list[ActionItem],
    generator: SectionGenerator,
    *,
    title: str,
    previous: PipelineRunResult | None = None,
    only: set[str] | None = None,
    emphasis: str | None = None,
    options=None,
) -> PipelineRunResult:
    """行动项循环的 TriggerFlow 版（契约与 ``generate.run_items`` 一致）。"""
    from .decompose import topological_order

    ordered = topological_order(items)
    rerun_ids: set[str] = set()
    if only:
        rerun_ids = {it.id for it in ordered if set(it.sections) & only}

    ctx = {
        "brief_text": brief.to_text(),
        "title": title,
        "emphasis": emphasis,
        "generator": generator,
        "max_retries": options.max_item_retries if options is not None else 2,
        "items": [it.model_dump() for it in ordered],
        "rerun_ids": rerun_ids,
        "results": dict(previous.results) if previous else {},
        "summaries": dict(previous.summaries) if previous else {},
        "prev_states": (
            {i: {"status": s.status, "attempts": s.attempts, "duration_ms": s.duration_ms}
             for i, s in previous.states.items()} if previous else {}
        ),
    }
    flow = build_flow()
    execution = flow.create_execution(concurrency=1, auto_close_timeout=1.0)
    snapshot = await execution.async_start(ctx)
    return snapshot.get("$final_result")["result"]
