"""11 课：投影——模型看到的是"当前状态"，不是历史日志。"""

from __future__ import annotations

from src.code.feishu_agent.contracts import EvidenceItem, Requirements
from src.code.feishu_agent.projection import project_context
from src.code.feishu_agent.workspace import TaskWorkspace, session_key


def make_data(**req) -> object:
    ws = TaskWorkspace(tempdir := __import__("tempfile").mkdtemp())
    data, _, _ = ws.load(session_key("t", "oc_p", "ou_p"))
    if req:
        data.requirements = Requirements.model_validate(req)
    return data


def test_known_facts_listed_and_missing_marked():
    data = make_data(destination="杭州", people=12)
    text = project_context(data)  # type: ignore[arg-type]
    assert "目的地：杭州" in text
    assert "人数：12" in text
    assert "（尚无）" not in text  # 有已知事实时不再出现占位
    assert "出发地" not in text.split("【待确认】")[0]  # 未填字段不冒充已知


def test_empty_session_shows_placeholder():
    data = make_data()
    text = project_context(data)  # type: ignore[arg-type]
    assert "（尚无）" in text


def test_asked_questions_guard_against_repeating():
    data = make_data()
    data.asked_questions = ["预算是否含交通？"]
    text = project_context(data)  # type: ignore[arg-type]
    assert "预算是否含交通？" in text
    assert "不要重复问" in text


def test_evidence_and_plan_and_user_text_included():
    data = make_data()
    data.evidence.append(EvidenceItem(tool="amap.maps_weather", summary="周六小雨"))
    data.plan.status = "draft"
    data.plan.summary = "两天一夜初稿"
    data.user_notes.append("别爬山")
    text = project_context(data, user_text="含交通")
    assert "amap.maps_weather：周六小雨" in text
    assert "两天一夜初稿" in text
    assert "别爬山" in text
    assert "【本轮用户消息】含交通" in text
