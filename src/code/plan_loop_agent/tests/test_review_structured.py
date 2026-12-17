"""B1：review 结构化入口——逐准则裁决+内容指纹；旧壳字符串逐字不变。"""
from __future__ import annotations

from src.code.plan_loop_agent.review import review_conditions, review_requirements


class ReviewFake:
    """按注入的 findings 原样返回（跳过真实模型）。"""

    def __init__(self, findings: list[dict]) -> None:
        self.findings = findings
        self.progress = None

    def request(self, **kwargs):
        return {"findings": self.findings}


CONTENT = "正文包含上线后回滚预案一节。\n试点期间首次夜间到访者达到 80%。"


def test_b1_review_requirements_structured_findings_and_fingerprint():
    outcome = review_requirements(
        ReviewFake([
            {"criterion_id": "C1", "met": True, "evidence_ids": ["P1"], "note": ""},
            {"criterion_id": "C2", "met": False, "note": "缺样本量口径"},
        ]),
        CONTENT,
        ["正文包含上线后回滚预案一节", "写明达标结论的最低样本量"],
    )
    assert [f.criterion_id for f in outcome.findings] == ["C1", "C2"]
    assert outcome.findings[0].failure_kind == "met"
    assert outcome.findings[1].failure_kind == "unmet"
    assert outcome.content_fingerprint
    assert all(f.content_fingerprint == outcome.content_fingerprint
               for f in outcome.findings)


def test_b1_review_conditions_shell_strings_unchanged():
    fake = ReviewFake([
        {"criterion_id": "C1", "met": True, "evidence_ids": ["P1"]},
        {"criterion_id": "C2", "met": False, "note": "缺样本量口径"},
    ])
    assert review_conditions(fake, CONTENT, [
        "正文包含上线后回滚预案一节", "写明达标结论的最低样本量",
    ]) == ["写明达标结论的最低样本量（缺样本量口径）"]


def test_b1_review_conditions_missing_and_duplicate_strings():
    fake = ReviewFake([{"criterion_id": "C1", "met": True, "evidence_ids": ["P1"]}])
    failures = review_conditions(fake, CONTENT, ["条件一", "条件二"])
    assert failures == ["条件二（评审缺失或重复）"]


def test_b1_review_requirements_absence_and_unlocatable_kinds():
    fake = ReviewFake([
        {"criterion_id": "C1", "met": True, "absence_checked": True,
         "note": "逐段查找未出现"},                                # 纯禁止项放行
        {"criterion_id": "C2", "met": True, "evidence": "不在正文里的话"},  # 引文无法定位
        {"criterion_id": "C3", "met": True, "evidence_ids": ["P99"]},      # 不存在片段
        {"criterion_id": "C9", "met": True},                        # 未知 ID
    ])
    outcome = review_requirements(
        fake, CONTENT,
        ["正文不出现上线后收益数字", "正文包含上线后回滚预案一节", "正文包含回滚预案", "多余条件"],
    )
    kinds = {f.criterion_id: f.failure_kind for f in outcome.findings}
    assert kinds["C1"] == "absence_ok"
    assert kinds["C2"] == "unlocatable_quote"
    assert kinds["C3"] == "invalid_evidence"
    assert outcome.unexpected_ids == ["C9"]
    failures = review_conditions(fake, CONTENT,
                                 ["正文不出现上线后收益数字", "正文包含上线后回滚预案一节",
                                  "正文包含回滚预案", "多余条件"])
    assert failures == [
        "评审返回未知条件 ID：C9",
        "正文包含上线后回滚预案一节（引文无法在正文中定位）",
        "正文包含回滚预案（使用了不存在的正文片段）",
        "多余条件（评审缺失或重复）",
    ]
