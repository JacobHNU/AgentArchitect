"""TriggerFlow 招聘抽取项目。

目的：用“命名事件”推进方式实现同一套 6 阶段 / 8 节点招聘流水线。
功能：
- START → split → 三路 *_ready → 三路抽取 → *_done → 汇聚门 3/3 → merge
- structure → passed 或 failed；failed 只重发对应组的 *_ready
- business → passed / rejected / evidence_missing；证据缺失进入人工复核
使用方式：
    python -m src.code.triggerflow_job_pipeline.main --text "招聘原文"
    python -m src.code.triggerflow_job_pipeline.main --file job.txt

说明：演示版的人工复核是终态，不阻塞命令行；生产环境可在 human_review
     里使用 await data.async_pause_for(resume_event="review_done")。
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from agently import TriggerFlow

from ..shared.contract import JobPosting
from ..shared.flow_utils import (
    group_for_path,
    issues_to_dict,
    merge_partials,
    result_payload,
    split_text,
)
from ..shared.llm import extract_group
from ..shared.validation import check_business, decide_status, validate_structure

MAX_ATTEMPTS = 2
GROUPS = ("basic", "salary", "requirements")
LOCK = asyncio.Lock()

SAMPLE_TEXT = """【高级后端工程师】示例科技 · 杭州·西湖区
薪资 25-40K·14薪，本科及以上，3 年以上经验。
负责交易链路服务；要求熟悉 Python、Go，了解 Kafka。支持混合办公。
公司规模 500 人，福利包含餐补与年度体检。"""


async def split(data) -> None:
    source = data.value.get("source") if isinstance(data.value, dict) else str(data.value)
    groups = split_text(source)
    data.set_state("source_text", source)
    data.set_state("groups", groups)
    data.set_state("attempts", {})
    data.set_state("raw", {})
    data.set_state("done", {})
    data.set_state("gate_open", True)

    await data.async_emit_nowait("basic_ready", groups["basic"])
    await data.async_emit_nowait("salary_ready", groups["salary"])
    await data.async_emit_nowait("requirements_ready", groups["requirements"])


def _make_extractor(group: str):
    async def handler(data) -> None:
        async with LOCK:
            attempts = data.get_state("attempts") or {}
            attempts[group] = attempts.get(group, 0) + 1
            data.set_state("attempts", attempts)

        # 同步模型调用放到线程里，三路才能并发
        record = await asyncio.to_thread(extract_group, group, data.value)
        data.set_state(group, record["data"])

        async with LOCK:
            raw = data.get_state("raw") or {}
            raw[group] = record["text"]
            data.set_state("raw", raw)

        await data.async_emit(
            f"{group}_done",
            {
                "group": group,
                "data": record["data"],
                "ok": record["ok"],
                "error": record["error"],
            },
        )

    handler.__name__ = f"extract_{group}"
    return handler


async def merge_gate(data) -> None:
    payload = data.value if isinstance(data.value, dict) else {}
    emit = False
    async with LOCK:
        done = data.get_state("done") or {}
        done[payload.get("group")] = payload
        data.set_state("done", done)
        if data.get_state("gate_open") and all(group in done for group in GROUPS):
            data.set_state("gate_open", False)
            emit = True

    if emit:
        await data.async_emit("all_extracted", done)


async def merge(data) -> None:
    done = data.value or {}

    def partial(group: str):
        item = done.get(group) or {}
        return item.get("data")

    candidate = merge_partials(partial("basic"), partial("salary"), partial("requirements"))
    data.set_state("candidate", candidate)
    await data.async_emit("merged", candidate)


async def structure(data) -> None:
    posting, issues = validate_structure(data.value)
    posting_data = posting.model_dump(mode="json") if posting is not None else None
    data.set_state("posting", posting_data)
    data.set_state("structure_issues", issues_to_dict(issues))

    if posting_data is not None:
        await data.async_emit("structure_passed", posting_data)
    else:
        await data.async_emit("structure_failed", issues_to_dict(issues))


async def repair_router(data) -> None:
    issues = data.value or []
    group = group_for_path(issues[0]["path"]) if issues else None
    attempts = data.get_state("attempts") or {}

    if group is None or attempts.get(group, 0) >= MAX_ATTEMPTS:
        data.set_state("status", "rejected")
        await data.async_emit("retry_exhausted", issues)
        return

    data.set_state("gate_open", True)
    groups = data.get_state("groups") or {}
    await data.async_emit(f"{group}_ready", groups.get(group, data.get_state("source_text") or ""))


async def business(data) -> None:
    posting = JobPosting.model_validate(data.value)
    issues = check_business(posting, data.get_state("source_text") or "")
    attempts = data.get_state("attempts") or {}
    status = decide_status(issues, sum(attempts.values()))
    data.set_state("status", status)
    data.set_state("business_issues", issues_to_dict(issues))

    payload = posting.model_dump(mode="json")
    if status == "human_review":
        await data.async_emit("evidence_missing", payload)
    elif status == "rejected":
        await data.async_emit("business_failed", payload)
    else:
        await data.async_emit("business_passed", payload)


async def human_review(data) -> None:
    # 演示版：直接标记为 human_review 并进入交付；生产环境可改为 pause_for。
    data.set_state("status", "human_review")
    await data.async_emit("review_done", data.value)


async def deliver(data) -> None:
    posting_data = data.get_state("posting")
    posting = JobPosting.model_validate(posting_data) if posting_data else None
    status = data.get_state("status") or ("accepted" if posting is not None else "rejected")
    payload = result_payload(
        status=status,
        posting=posting,
        structure_issues=data.get_state("structure_issues") or [],
        business_issues=data.get_state("business_issues") or [],
        attempts=data.get_state("attempts") or {},
        raw=data.get_state("raw") or {},
    )
    data.set_result(payload)


def build_flow() -> TriggerFlow:
    flow = TriggerFlow(name="job-pipeline-triggerflow")
    flow.when("START").to(split)

    for group in GROUPS:
        flow.when(f"{group}_ready").to(_make_extractor(group))
        flow.when(f"{group}_done").to(merge_gate)

    flow.when("all_extracted").to(merge)
    flow.when("merged").to(structure)
    flow.when("structure_passed").to(business)
    flow.when("structure_failed").to(repair_router)
    flow.when("business_passed").to(deliver)
    flow.when("business_failed").to(deliver)
    flow.when("evidence_missing").to(human_review)
    flow.when("review_done").to(deliver)
    flow.when("retry_exhausted").to(deliver)
    return flow


async def run(text: str) -> dict:
    global LOCK
    LOCK = asyncio.Lock()  # 每次运行使用新的锁，避免绑定到已关闭的事件循环
    flow = build_flow()
    execution = flow.create_execution(concurrency=3, auto_close_timeout=1.0)
    snapshot = await execution.async_start({"source": text})
    return snapshot.get("$final_result") or {}


def main() -> None:
    parser = argparse.ArgumentParser(description="TriggerFlow 招聘抽取流水线")
    parser.add_argument("--text", default="", help="招聘原文")
    parser.add_argument("--file", default="", help="从文件读取招聘原文")
    args = parser.parse_args()

    text = Path(args.file).read_text(encoding="utf-8") if args.file else (args.text or SAMPLE_TEXT)
    result = asyncio.run(run(text))

    print(json.dumps({"status": result.get("status"), "posting": result.get("posting")}, ensure_ascii=False, indent=2))
    print(
        json.dumps(
            {
                "attempts": result.get("attempts", {}),
                "structure_issues": len(result.get("structure_issues", [])),
                "business_issues": len(result.get("business_issues", [])),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
