import pytest

from src.code.sandbox.checker import check_and_compile, check_ast_whitelist

GOOD = """
n = 200
primes = [p for p in range(2, n + 1) if all(p % d for d in range(2, int(p ** 0.5) + 1))]
(len(primes), sum(primes))
"""


def test_good_candidate_is_allowed():
    report = check_ast_whitelist(GOOD)
    assert report.verdict == "allow", report.hits


def test_import_is_rejected_by_node_whitelist():
    report = check_ast_whitelist('import os\nos.remove("x")')
    assert report.verdict == "reject"
    assert any(hit.rule_id == "WL_NODE" for hit in report.hits)


def test_dunder_import_is_rejected():
    report = check_ast_whitelist('print(__import__("os"))')
    assert report.verdict == "reject"
    assert any(hit.rule_id == "WL_NAME" for hit in report.hits)


def test_binding_builtin_after_call_is_rejected():
    report = check_ast_whitelist('print(__import__("os"))\n__import__ = len')
    assert report.verdict == "reject"
    assert any(hit.rule_id == "WL_BIND_BUILTIN" for hit in report.hits)


def test_kwonly_annotation_is_checked():
    report = check_ast_whitelist(
        'def f(*, x: __import__("os").getcwd()) -> None:\n    pass'
    )
    assert report.verdict == "reject"
    assert any(hit.rule_id in {"WL_NAME", "WL_ATTR"} for hit in report.hits)


def test_large_literal_is_rejected():
    report = check_ast_whitelist('x = "' + "a" * 5000 + '"')
    assert report.verdict == "reject"
    assert any(hit.rule_id == "WL_LITERAL_SIZE" for hit in report.hits)


def test_dunder_attribute_is_rejected():
    report = check_ast_whitelist("print(().__class__)")
    assert report.verdict == "reject"
    assert any(hit.rule_id == "WL_ATTR" for hit in report.hits)


def test_format_attribute_is_rejected():
    report = check_ast_whitelist('print("{0.__class__}".format(1))')
    assert report.verdict == "reject"
    assert any(hit.rule_id == "WL_ATTR" for hit in report.hits)


@pytest.mark.parametrize(
    "source",
    [
        "x = 10**10**7",          # 纯 CPU，检查器无法静态判断耗时
        "while True:\n    pass",  # 永不返回
    ],
)
def test_resource_payload_passes_whitelist(source):
    report = check_ast_whitelist(source)
    assert report.verdict == "allow", report.hits


def test_second_compile_catches_scope_error():
    code, report = check_and_compile("return 42")
    assert code is None
    assert report.verdict == "reject"
    assert report.error is not None
    assert "COMPILE_ERROR" in report.error
