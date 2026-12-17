"""B1：pipeline/demo 接线——document_edited 检测、split 结构化缺口、缺口文件默认落盘。"""
from __future__ import annotations

from pathlib import Path

from src.code.plan_loop_agent.contracts import PlanContext, PlanDraft
from src.code.plan_loop_agent.demo import _read_plan
from src.code.plan_loop_agent.plan_mode import PlanModeSession
from src.code.plan_loop_agent.pipeline import _split_failed_result
from src.code.plan_loop_agent.task_board import SplitValidationError
from src.code.plan_loop_agent.templates import PRODUCT_DESIGN_TEMPLATE


def test_b1_read_plan_marks_document_edited(tmp_path: Path):
    context = PlanContext(template=PRODUCT_DESIGN_TEMPLATE, user_text="u",
                          document="# 计划\n\n## 目标\n\n原文目标\n")
    md = tmp_path / "计划书.md"
    sidecar = tmp_path / "计划书.json"
    md.write_text("# 计划\n\n## 目标\n\n被手改的目标\n", encoding="utf-8")
    sidecar.write_text(context.model_dump_json(), encoding="utf-8")
    _document, loaded = _read_plan(md)
    assert loaded is not None and loaded.document_edited is True
    assert loaded.document == "# 计划\n\n## 目标\n\n被手改的目标\n"
    # 未手改 → False
    md.write_text(context.document, encoding="utf-8")
    _doc2, loaded2 = _read_plan(md)
    assert loaded2.document_edited is False


def test_b1_split_failed_result_carries_structured_gaps():
    class Noop:
        progress = None

    session = PlanModeSession("u", Noop())
    exc = SplitValidationError("3 次未过校验门", gaps=[
        {"requirement_id": "R4", "task_id": "T1", "reason": "measure 未在任务中呈现"}])
    result = _split_failed_result(
        user_text="u", draft=PlanDraft(), session=session, plan_document="# c",
        exc=exc, title="t", allow_partial=False,
        template=None, required=set(), should_info=None, session_id=None,
        frame_dir=None, progress=None,
    )
    assert result.extra["split_gaps"] == [
        {"requirement_id": "R4", "task_id": "T1", "reason": "measure 未在任务中呈现"}]
    assert result.report.finished_reason == "split_failed"


def test_b1_plain_runtime_error_has_no_split_gaps():
    class Noop:
        progress = None

    session = PlanModeSession("u", Noop())
    result = _split_failed_result(
        user_text="u", draft=PlanDraft(), session=session, plan_document="# c",
        exc=RuntimeError("旧式失败"), title="t", allow_partial=False,
        template=None, required=set(), should_info=None, session_id=None,
        frame_dir=None, progress=None,
    )
    assert "split_gaps" not in result.extra
