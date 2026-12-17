"""循环生成、组装、九步编排与局部重跑的离线测试（伪生成器，不碰网络）。"""

from __future__ import annotations

import pytest

from src.code.product_agent.assemble import (
    MissingSectionsError,
    SectionTooShortError,
    assemble,
    consistency_issues,
    to_markdown,
)
from src.code.product_agent.case import DEFAULT_TITLE, MEETING_ASSISTANT_BRIEF
from src.code.product_agent.contracts import SECTION_KEYS, SectionDraft
from src.code.product_agent.decompose import default_decomposition
from src.code.product_agent.generate import run_items
from src.code.product_agent.model import ModelOutputError, SectionGenerator
from src.code.product_agent.pipeline import rerun_section, run_pipeline


def _content(tag: str) -> str:
    return f"{tag}的具体结论。" + "细" * 100


def plan_payload(order=None) -> dict:
    """一次生成的罐头返回：可乱序，title 缺失由工程侧补。"""
    keys = list(order or SECTION_KEYS)
    return {"title": "t", "sections": [
        {"key": k, "summary": f"{k} 概要", "content": _content(k)} for k in keys
    ]}


class FakeGenerator(SectionGenerator):
    """按行动项 id 返回罐头输出；fail_ids 中的任务永远失败。"""

    def __init__(self, outputs=None, fail_ids=()):
        super().__init__()
        self.outputs = outputs or {}
        self.fail_ids = set(fail_ids)
        self.requests: list[tuple[str, dict[str, str], str | None]] = []

    def request_sections(self, item, case_text, upstream, emphasis=None):
        self.requests.append((item.id, dict(upstream), emphasis))
        if item.id in self.fail_ids:
            raise ModelOutputError("罐头失败")
        parts = {}
        for key in item.sections:
            content = self.outputs.get(item.id, {}).get(key) or _content(f"{item.id}-{key}")
            parts[key] = SectionDraft(key=key, summary=f"{item.id} 的 {key} 概要",
                                      content=content)
        return parts


def test_run_items_happy_path():
    brief = MEETING_ASSISTANT_BRIEF
    gen = FakeGenerator()
    result = run_items(brief, default_decomposition(), gen, title=DEFAULT_TITLE)

    assert result.blocked == []
    assert set(result.results) == set(SECTION_KEYS)
    assert all(s.status == "done" for s in result.states.values())
    # T2 只拿到 T1 的概要，不拿全文（§2.4：上游只传摘要）
    t2_id, t2_upstream, t2_emphasis = gen.requests[1]
    assert t2_id == "T2"
    assert t2_upstream == {
        "background": "T1 的 background 概要",
        "users": "T1 的 users 概要",
    }
    assert t2_emphasis is None  # 没有路由决策时无侧重块
    # T4 依赖 T1–T3，拿到六个部分的概要
    _, t4_upstream, _ = gen.requests[3]
    assert set(t4_upstream) == {"background", "users", "value", "scenarios",
                                "features", "interaction"}


def test_failure_isolation():
    gen = FakeGenerator(fail_ids={"T2"})
    result = run_items(MEETING_ASSISTANT_BRIEF, default_decomposition(), gen,
                       title=DEFAULT_TITLE)

    assert result.states["T1"].status == "done"
    assert result.states["T2"].status == "blocked"
    assert result.states["T2"].attempts == 2          # 应用级重试预算
    assert result.states["T3"].status == "blocked"
    assert "上游未完成" in result.states["T3"].error
    assert result.states["T4"].status == "blocked"
    # 失败隔离：只为 T1 与 T2 发起过请求（T2 两次），T3/T4 不发请求
    requested = [item_id for item_id, _, _ in gen.requests]
    assert requested == ["T1", "T2", "T2"]


def test_assemble_and_markdown():
    results = {k: _content(k) for k in SECTION_KEYS}
    summaries = {k: f"{k} 概要" for k in SECTION_KEYS}

    with pytest.raises(MissingSectionsError) as exc:
        assemble({k: v for k, v in results.items() if k != "risks"}, summaries,
                 title=DEFAULT_TITLE)
    assert exc.value.keys == ["risks"]

    short = dict(results)
    short["value"] = "不够长"
    with pytest.raises(SectionTooShortError) as exc:
        assemble(short, summaries, title=DEFAULT_TITLE)
    assert exc.value.key == "value"

    plan = assemble(results, summaries, title=DEFAULT_TITLE)
    assert tuple(s.key for s in plan.sections) == SECTION_KEYS
    assert plan.sections[0].summary == "background 概要"

    document = to_markdown(plan)
    assert document.startswith(f"# {DEFAULT_TITLE}")
    assert "## 文档摘要" in document
    for key in SECTION_KEYS:
        assert _content(key) in document


def test_consistency_issues():
    results = {k: _content(k) for k in SECTION_KEYS}
    results["features"] = _content("功能清单但没有边界表述")
    results["risks"] = _content("风险与验证方式：离线验证 + 小流量验证")
    plan = assemble(results, {k: "" for k in SECTION_KEYS}, title=DEFAULT_TITLE)
    issues = consistency_issues(plan)
    assert len(issues) == 1
    assert "MVP 边界" in issues[0]

    results["features"] = _content("功能清单；明确不做：通用项目管理")
    plan2 = assemble(results, {k: "" for k in SECTION_KEYS}, title=DEFAULT_TITLE)
    assert consistency_issues(plan2) == []


def test_run_pipeline_and_rerun_section():
    brief = MEETING_ASSISTANT_BRIEF
    gen = FakeGenerator()
    run = run_pipeline(brief, title=DEFAULT_TITLE, generator=gen,
                       items=default_decomposition())
    assert run.plan is not None
    assert run.document.startswith(f"# {DEFAULT_TITLE}")
    assert [s.id for s in run.states.values()] == ["T1", "T2", "T3", "T4"]

    gen2 = FakeGenerator(outputs={"T3": {
        "features": _content("新功能方案；明确不做：绩效评价"),
        "interaction": _content("新交互方案"),
    }})
    rerun = rerun_section(run, brief, key="features", generator=gen2,
                          items=default_decomposition())
    # 只重跑了 T3（§2.7：修改成本与重生成整篇无关）
    assert [item_id for item_id, _, _ in gen2.requests] == ["T3"]
    assert rerun.states["T1"].status == "done"
    assert rerun.states["T3"].status == "done"
    assert rerun.results["features"] == _content("新功能方案；明确不做：绩效评价")
    assert rerun.results["background"] == run.results["background"]  # 其余沿用
    assert rerun.plan is not None
    assert "新功能方案" in rerun.document


def test_generate_once_with_injected_requester():
    requester_calls: list[str] = []

    def requester(payload: str, instruct: str) -> dict:
        requester_calls.append(instruct[:20])
        return plan_payload(order=list(reversed(SECTION_KEYS)))  # 乱序返回

    gen = SectionGenerator(requester=requester)
    plan = gen.request_plan(MEETING_ASSISTANT_BRIEF.to_text(), DEFAULT_TITLE)

    # 工程侧收敛：乱序草稿按固定顺序重排，缺失 title 用 SECTION_TITLES 补齐
    assert tuple(s.key for s in plan.sections) == SECTION_KEYS
    assert plan.sections[0].title == "产品背景"
    assert gen.calls[0]["kind"] == "plan"
    assert requester_calls


def test_requester_invalid_output_raises_model_output_error():
    gen = SectionGenerator(requester=lambda p, i: {"sections": []})
    item = default_decomposition()[0]

    with pytest.raises(ModelOutputError):
        gen.request_sections(item, "case", {})


def test_run_pipeline_with_decision_emphasis():
    from src.code.product_agent.contracts import RouteDecision
    from src.code.product_agent.model import build_item_payload

    decision = RouteDecision(mode="technical", confidence=0.9,
                             reason="用户关注集成与依赖")
    gen = FakeGenerator()
    run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                       generator=gen, items=default_decomposition(),
                       decision=decision)
    # 每个行动项的 payload 都带上侧重说明
    for item_id, _, emphasis in gen.requests:
        assert emphasis is not None
        assert "technical" in emphasis
        assert "features、implementation、risks" in emphasis
    assert run.decision is decision  # 决策留痕（§3.3 可观测）


def test_run_pipeline_without_decision_has_no_emphasis():
    gen = FakeGenerator()
    run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                       generator=gen, items=default_decomposition())
    assert all(em is None for _, _, em in gen.requests)
    assert run.decision is None


def test_rerun_section_inherits_previous_decision():
    from src.code.product_agent.contracts import RouteDecision

    decision = RouteDecision(mode="scenario", confidence=0.8, reason="关注流程")
    gen = FakeGenerator()
    run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                       generator=gen, items=default_decomposition(),
                       decision=decision)
    gen2 = FakeGenerator()
    rerun = rerun_section(run, MEETING_ASSISTANT_BRIEF, key="features",
                          generator=gen2, items=default_decomposition())
    # 重跑自动沿用上一轮的侧重口径
    assert len(gen2.requests) == 1
    emphasis = gen2.requests[0][2]
    assert emphasis is not None and "scenario" in emphasis
    assert rerun.decision is run.decision


def test_build_item_payload_emphasis_block():
    from src.code.product_agent.model import build_item_payload

    item = default_decomposition()[2]  # T3
    with_block = build_item_payload(item, "需求", {}, emphasis="侧重说明文本")
    assert "【本次侧重】" in with_block
    assert "侧重说明文本" in with_block
    without = build_item_payload(item, "需求", {})
    assert "【本次侧重】" not in without


def test_loop_engine_parity():
    # 双后端同契约：loop（顺序循环）与默认的 flow（TriggerFlow）结果一致
    gen = FakeGenerator()
    run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                       generator=gen, items=default_decomposition(), engine="loop")
    assert set(run.results) == set(SECTION_KEYS)
    assert [i for i, _, _ in gen.requests] == ["T1", "T2", "T3", "T4"]
    assert run.plan is not None and run.document.startswith(f"# {DEFAULT_TITLE}")

    gen2 = FakeGenerator()
    run2 = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                        generator=gen2, items=default_decomposition(), engine="flow")
    assert run2.results == run.results  # 相同输入 → 相同产物结构
    assert run2.states["T1"].status == "done"
