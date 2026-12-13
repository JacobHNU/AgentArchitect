"""契约层与拆解层的离线测试：结构校验、拓扑排序、行动项输出收敛。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.code.product_agent.contracts import (
    MIN_CONTENT,
    SECTION_KEYS,
    SECTION_TITLES,
    ActionItem,
    ItemOutput,
    ProductPlan,
    ProductSection,
    SectionDraft,
)
from src.code.product_agent.decompose import (
    default_decomposition,
    item_for_section,
    topological_order,
)


def _content(tag: str) -> str:
    return f"{tag}的具体结论。" + "细" * 100  # > MIN_CONTENT


def _section(key: str) -> ProductSection:
    return ProductSection(key=key, title=SECTION_TITLES[key],
                          summary=f"{key} 概要", content=_content(key))


def _plan(order: list[str] | None = None) -> ProductPlan:
    keys = list(order or SECTION_KEYS)
    return ProductPlan(title="测试计划", sections=[_section(k) for k in keys])


class TestProductPlan:
    def test_valid_plan_has_fixed_order(self):
        plan = _plan()
        assert tuple(s.key for s in plan.sections) == SECTION_KEYS
        assert len(plan.sections) == 8

    def test_rejects_disordered_sections(self):
        with pytest.raises(ValidationError):
            _plan(order=["users", "background"] + list(SECTION_KEYS)[2:])

    def test_rejects_missing_section(self):
        keys = [k for k in SECTION_KEYS if k != "risks"]
        with pytest.raises(ValidationError):
            _plan(order=keys)

    def test_rejects_short_content(self):
        with pytest.raises(ValidationError):
            ProductSection(key="users", title="目标用户", summary="",
                           content="太短")


class TestItemOutput:
    def _item(self):
        return default_decomposition()[0]  # T1: background + users

    def _draft(self, key):
        return SectionDraft(key=key, summary="s", content=_content(key))

    def test_collect_ok(self):
        item = self._item()
        out = ItemOutput(sections=[self._draft("background"), self._draft("users")])
        parts = out.collect(item)
        assert set(parts) == {"background", "users"}

    def test_collect_rejects_extra_key(self):
        item = self._item()
        out = ItemOutput(sections=[self._draft("background"), self._draft("users"),
                                   self._draft("value")])
        with pytest.raises(ValueError, match="声明之外"):
            out.collect(item)

    def test_collect_rejects_missing_key(self):
        item = self._item()
        out = ItemOutput(sections=[self._draft("background")])
        with pytest.raises(ValueError, match="缺少部分"):
            out.collect(item)

    def test_collect_rejects_duplicate_key(self):
        item = self._item()
        out = ItemOutput(sections=[self._draft("background"), self._draft("background")])
        with pytest.raises(ValueError, match="重复"):
            out.collect(item)


class TestTopologicalOrder:
    def test_default_decomposition_is_sequential(self):
        items = default_decomposition()
        assert [it.id for it in topological_order(items)] == ["T1", "T2", "T3", "T4"]

    def test_order_is_independent_of_input_order(self):
        items = list(reversed(default_decomposition()))
        assert [it.id for it in topological_order(items)] == ["T1", "T2", "T3", "T4"]

    def test_rejects_cycle(self):
        items = [
            ActionItem(id="A", goal="g", sections=["background"], depends_on=["B"],
                       input_spec=["m"], output_spec={"background": "r"}, acceptance=["a"]),
            ActionItem(id="B", goal="g", sections=["users"], depends_on=["A"],
                       input_spec=["m"], output_spec={"users": "r"}, acceptance=["a"]),
        ]
        with pytest.raises(ValueError, match="成环"):
            topological_order(items)

    def test_rejects_unknown_dependency(self):
        items = [
            ActionItem(id="A", goal="g", sections=["background"], depends_on=["X"],
                       input_spec=["m"], output_spec={"background": "r"}, acceptance=["a"]),
        ]
        with pytest.raises(ValueError, match="不存在的任务"):
            topological_order(items)


def test_item_for_section():
    items = default_decomposition()
    assert item_for_section(items, "features").id == "T3"
    assert item_for_section(items, "risks").id == "T4"
    with pytest.raises(KeyError):
        item_for_section(items, "pricing")
