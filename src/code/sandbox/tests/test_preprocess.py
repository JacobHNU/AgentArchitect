from src.code.sandbox.preprocess import clean_source, fingerprint


def test_extract_single_fenced_block():
    src, err = clean_source("说明文字\n```python\nprint(1)\n```\n结束")
    assert err is None
    assert src == "print(1)"


def test_multiple_fences_are_ambiguous():
    src, err = clean_source("方案一：\n```python\nprint(1)\n```\n方案二：\n```python\nprint(2)\n```")
    assert src is None
    assert err.startswith("AMBIGUOUS_BLOCKS")


def test_empty_fence_is_rejected():
    src, err = clean_source("```python\n   \n```")
    assert src is None
    assert err.startswith("EMPTY_PROGRAM")


def test_bom_dedent_and_crlf_are_normalized():
    src, err = clean_source("\ufeff    print(1)\r\n")
    assert err is None
    assert src == "print(1)\n"


def test_fingerprint_is_stable_and_short():
    a = fingerprint("print(1)")
    b = fingerprint("print(1)")
    c = fingerprint("print(2)")
    assert a == b
    assert a != c
    assert len(a) == 12
