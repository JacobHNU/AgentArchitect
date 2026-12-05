"""LangGraph 招聘抽取项目。

目的：用“轮（superstep）”推进方式实现 6 阶段 / 8 节点招聘流水线。
功能：
- START → split → 三路并行抽取 → merge → structure → business → deliver
- 结构失败时条件边回到对应抽取组，最多重试 2 次
- 业务矛盾 → rejected；证据缺失 → human_review
使用方式：
    python -m src.code.langgraph_job_pipeline.main --text "招聘原文"
    python -m src.code.langgraph_job_pipeline.main --file job.txt
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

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

SAMPLE_TEXT = """【高级后端工程师】示例科技 · 杭州·西湖区
薪资 25-40K·14薪，本科及以上，3 年以上经验。
负责交易链路服务；要求熟悉 Python、Go，了解 Kafka。支持混合办公。
公司规模 500 人，福利包含餐补与年度体检。"""


def _merge_dict(left: dict | None, right: dict | None) -> dict:
    return {**(left or {}), **(right or {})}


class RecruitState(TypedDict, total=False):
    source_text: str
    groups: dict[str, str]
    basic: dict | None
    salary: dict | None
    requirements: dict | None
    attempts: Annotated[dict[str, int], _merge_dict]
    raw: Annotated[dict[str, str], _merge_dict]
    candidate: dict
    posting: dict | None
    structure_issues: list[dict]
    business_issues: list[dict]
    status: str
    result: dict


def split_node(state: RecruitState) -> dict:
    return {"groups": split_text(state["source_text"])}


def _extract_node(group: str):
    def node(state: RecruitState) -> dict:
        attempt = (state.get("attempts") or {}).get(group, 0) + 1
        record = extract_group(group, (state.get("groups") or {}).get(group, state["source_text"]))
        return {
            group: record["data"],
            "attempts": {group: attempt},
            "raw": {group: record["text"]},
        }

    return node


def merge_node(state: RecruitState) -> dict:
    candidate = merge_partials(
        state.get("basic"),
        state.get("salary"),
        state.get("requirements"),
    )
    return {"candidate": candidate}


def structure_node(state: RecruitState) -> dict:
    posting, issues = validate_structure(state.get("candidate"))
    return {
        "posting": posting.model_dump(mode="json") if posting is not None else None,
        "structure_issues": issues_to_dict(issues),
    }


def route_structure(state: RecruitState) -> str:
    if state.get("posting"):
        return "business"
    issues = state.get("structure_issues") or []
    if not issues:
        return "deliver"
    group = group_for_path(issues[0]["path"])
    attempts = state.get("attempts") or {}
    if group is None or attempts.get(group, 0) >= MAX_ATTEMPTS:
        return "deliver"
    return f"retry_{group}"


def business_node(state: RecruitState) -> dict:
    posting = JobPosting.model_validate(state["posting"])
    issues = check_business(posting, state["source_text"])
    total_attempts = sum((state.get("attempts") or {}).values())
    return {
        "business_issues": issues_to_dict(issues),
        "status": decide_status(issues, total_attempts),
    }


def deliver_node(state: RecruitState) -> dict:
    status = state.get("status") or ("accepted" if state.get("posting") else "rejected")
    posting_data = state.get("posting")
    posting = JobPosting.model_validate(posting_data) if posting_data else None
    payload = result_payload(
        status=status,
        posting=posting,
        structure_issues=state.get("structure_issues") or [],
        business_issues=state.get("business_issues") or [],
        attempts=state.get("attempts") or {},
        raw=state.get("raw") or {},
    )
    print(json.dumps({"status": payload["status"], "posting": payload["posting"]}, ensure_ascii=False, indent=2))
    return {"result": payload}


def build_graph():
    graph = StateGraph(RecruitState)
    graph.add_node("split", split_node)
    for group in GROUPS:
        graph.add_node(f"extract_{group}", _extract_node(group))
    graph.add_node("merge", merge_node)
    graph.add_node("structure", structure_node)
    graph.add_node("business", business_node)
    graph.add_node("deliver", deliver_node)

    graph.add_edge(START, "split")
    for group in GROUPS:
        graph.add_edge("split", f"extract_{group}")
        graph.add_edge(f"extract_{group}", "merge")
    graph.add_edge("merge", "structure")
    graph.add_conditional_edges(
        "structure",
        route_structure,
        {
            "business": "business",
            "retry_basic": "extract_basic",
            "retry_salary": "extract_salary",
            "retry_requirements": "extract_requirements",
            "deliver": "deliver",
        },
    )
    graph.add_edge("business", "deliver")
    graph.add_edge("deliver", END)
    return graph.compile()


def main() -> None:
    parser = argparse.ArgumentParser(description="LangGraph 招聘抽取流水线")
    parser.add_argument("--text", default="", help="招聘原文")
    parser.add_argument("--file", default="", help="从文件读取招聘原文")
    args = parser.parse_args()

    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    else:
        text = args.text or SAMPLE_TEXT

    final_state = build_graph().invoke({"source_text": text, "attempts": {}, "raw": {}})
    result = final_state.get("result")
    if result is None:
        raise RuntimeError("流水线没有产出结果")
    print(
        json.dumps(
            {
                "status": result["status"],
                "attempts": result["attempts"],
                "structure_issues": len(result["structure_issues"]),
                "business_issues": len(result["business_issues"]),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
