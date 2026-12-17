"""N18 形态判定回归（2026-12-16 修复轮）：语义规则 → 分句三层形态判定。

覆盖：
- 否定分句放行（合规声明不是违规）；
- 正文内容要求放行（「正文包含上线后回滚预案一节」可凭正文核对）；
- 结果论据拒（「试点确认率达到 70%」「上线后留存 40%」——修复前的漏检）；
- 拒绝消息不回显违规分句原文（切断自指反馈）；
- SPLIT_INSTRUCT 规则 13 带正反例。
"""

from __future__ import annotations

import pytest

from src.code.plan_loop_agent.contracts import Task, hit_in_negation_context
from src.code.plan_loop_agent.loop import GenerationOutput, verify
from src.code.plan_loop_agent.task_board import (
    SPLIT_INSTRUCT,
    _LEGAL_EXAMPLE,
    _check_done_when_items,
    split_tasks,
)

# 真实日志 20261216_143049 中被 3 连败的原始句（否定式声明）
LOG_SENTENCE_1 = "未引用未发生的外部数据或上线后结果作为论据"
LOG_SENTENCE_2 = "全文不含引用未发生的外部数据或上线后结果的表述"
LOG_SENTENCE_3 = "不含上线后结果、外部系统数据等未发生事项的表述"


class SplitFake:
    def __init__(self, payload):
        self.payload = payload

    def request(self, **kwargs):
        calls = getattr(self, "calls", None)
        payload = kwargs.get("payload", "")
        if calls is not None:
            calls.append(payload)
        return kwargs["out_model"].model_validate(self.payload)


# ---------------- A：否定分句放行 ----------------

def test_negation_context_detects_negated_clauses():
    assert hit_in_negation_context(LOG_SENTENCE_1, LOG_SENTENCE_1.find("上线后"))
    assert hit_in_negation_context(LOG_SENTENCE_2, LOG_SENTENCE_2.find("上线后"))
    assert hit_in_negation_context(LOG_SENTENCE_3, LOG_SENTENCE_3.find("上线后"))
    assert hit_in_negation_context("无上线后数据支撑", 1)


def test_check_done_when_accepts_user_log_negated_sentences():
    _check_done_when_items([LOG_SENTENCE_1, LOG_SENTENCE_2, LOG_SENTENCE_3], "T3")


# ---------------- A/B：合法形态放行，结果论据仍拒 ----------------

def test_content_requirement_passes_despite_denylist_word():
    # 另一测试助手指出的盲区：肯定式但指向正文内容的合法条目
    _check_done_when_items(["正文包含上线后回滚预案一节"], "T3")
    _check_done_when_items(["正文列出上线前的准备清单"], "T3")
    _check_done_when_items(["正文写明接入方案与决策条件"], "T7")


def test_result_evidence_still_rejected():
    with pytest.raises(ValueError, match="结果数据当论据"):
        _check_done_when_items(["上线后次日留存达到 40%"], "T3")
    with pytest.raises(ValueError, match="结果数据当论据"):
        _check_done_when_items(["试点确认率达到 70%"], "T3")  # 修复前漏检
    with pytest.raises(ValueError, match="结果数据当论据"):
        _check_done_when_items(["正文包含回滚预案，上线后留存达到 40%"], "T3")


def test_result_evidence_needs_future_stage_word():
    # 无未来阶段词共现的数字表述不判违规（避免误伤）
    _check_done_when_items(["正文包含 3 个场景"], "T3")
    _check_done_when_items(["正文包含业务问题、目标结果、范围边界"], "T1")


# ---------------- B：denylist 词命中且非否定非正文要求 → 拒 ----------------

def test_denylist_words_without_negation_or_content_req_rejected():
    with pytest.raises(ValueError, match="命中"):
        _check_done_when_items(["明天开始写正文"], "T1")
    with pytest.raises(ValueError, match="命中"):
        _check_done_when_items(["接入第三方系统后自动同步数据"], "T7")


def test_negation_does_not_span_clauses():
    # 否定只作用于所在分句：跨过逗号后的肯定式引用仍要拒绝
    text = "不含上线后数据，上线后留存达到 40%"
    assert hit_in_negation_context(text, text.find("上线后"))
    assert not hit_in_negation_context(text, text.rfind("上线后"))
    with pytest.raises(ValueError, match="结果数据当论据"):
        _check_done_when_items([text], "T3")


def test_granularity_unchanged():
    with pytest.raises(ValueError, match="超过 6 条"):
        _check_done_when_items([f"要点{i}" for i in range(7)], "T1")


# ---------------- C：拒绝消息不回显违规原文，教合法形式 ----------------

def test_reject_message_teaches_legal_form_not_verbatim():
    with pytest.raises(ValueError) as excinfo:
        _check_done_when_items(["上线后次日留存达到 40%"], "T3")
    msg = str(excinfo.value)
    assert _LEGAL_EXAMPLE in msg           # 教合法形式
    assert "40%" not in msg                # 不回显违规分句原文


def test_split_retry_payload_carries_legal_form_not_verbatim():
    bad = {"tasks": [
        {"title": "风险", "deliverable": "风险一节", "done_when": ["上线后确认率达到 70%"],
         "result_slot": "risks"},
    ]}
    calls: list[str] = []

    class SplitFake:
        def __init__(self, payload):
            self.payload = payload
            self.calls = calls  # 闭包引用外层列表（类体作用域不捕获，方法内捕获）

        def request(self, **kwargs):
            self.calls.append(kwargs.get("payload", ""))
            return kwargs["out_model"].model_validate(self.payload)

    with pytest.raises(RuntimeError, match="3 次尝试"):
        split_tasks("计划书", SplitFake(bad), max_attempts=3)

    retry_payload = calls[1]
    assert _LEGAL_EXAMPLE in retry_payload                 # 合法形式示例进了重试 payload
    assert "上线后确认率达到 70%" not in retry_payload      # 违规原文不回显（切断自指）


def test_split_instruct_has_positive_and_negative_examples():
    assert "正文包含上线后回滚预案一节" in SPLIT_INSTRUCT   # 正例
    assert "上线后确认率达到 70%" in SPLIT_INSTRUCT         # 反例
    assert "不引用" in SPLIT_INSTRUCT                       # 声明式禁写


# ---------------- loop.verify 层：否定语境放行 / 肯定声称仍 fatal ----------------

def _out(text: str) -> GenerationOutput:
    return GenerationOutput(
        content=text, self_check=[{"criterion": "有分层", "met": True, "note": "n"}])


def _task():
    from src.code.plan_loop_agent.contracts import Task

    return Task(id="T1", title="实现方案", deliverable="实现方案一节",
                done_when=["有分层"], result_slot="implementation")


def test_verify_fatal_skips_negated_mentions():
    negated = ("本方案不声称已接入飞书任务系统，接口仅列候选与决策条件；"
               "全文不含已上线模块的实测数据。" + "细" * 130)
    assert verify(_task(), _out(negated)).kind == "pass"


def test_verify_fatal_still_rejects_positive_claims():
    positive = "本方案已接入飞书任务系统，消息推送已上线。" + "细" * 130
    assert verify(_task(), _out(positive)).kind == "fatal"
