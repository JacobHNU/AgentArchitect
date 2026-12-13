"""runner.safe() 的离线回归：有限浮点必须原样保留（联调实测教训：三元链把 600.0 判成 inf）。"""

from __future__ import annotations

from src.code.sandbox.runner import safe


def test_finite_floats_pass_through():
    assert safe(600.0) == 600.0
    assert safe(-400.0) == -400.0
    assert safe(0.0) == 0.0
    assert safe(0.6) == 0.6


def test_non_finite_floats_become_strings():
    assert safe(float("inf")) == "inf"
    assert safe(float("-inf")) == "-inf"
    nan = float("nan")
    assert safe(nan) == "nan"


def test_mixed_tuple_keeps_ints_and_floats():
    assert safe((600.0, 400)) == [600.0, 400]
    assert safe([46, 4227, 0.5]) == [46, 4227, 0.5]
