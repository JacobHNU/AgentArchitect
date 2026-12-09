from src.code.sandbox.filters import (
    check_ast_blacklist,
    check_string_blacklist,
    check_wl_compact,
)

BYPASS = {
    "B1 importlib 拼接": 'import importlib\nm = importlib.import_module("o" + "s")\nprint(m.getpid())',
    "B2 内建 __import__": 'm = __import__("os")\nprint(m.getpid())',
    "B3 getattr 摸内建": 'imp = getattr(__builtins__, "__im" + "port__")\nm = imp("o" + "s")\nprint(m.getpid())',
    "B4 chr 拼模块名": 'import importlib\nm = importlib.import_module("".join(map(chr, [111, 115])))\nprint(m.getpid())',
    "B5 类继承链取模块": 'for c in ().__class__.__base__.__subclasses__():\n    if c.__name__ == "_wrap_close":\n        print("found")',
    "B6 模块属性别名": 'import pathlib\nprint(pathlib.os.getcwd())',
}

BENIGN = {
    "L1 普通统计": "total = 0\nfor i in range(10):\n    total += i\nprint(total)",
    "L2 推导式+f-string": "xs = [x * x for x in range(5)]\nprint(','.join(str(v) for v in xs))",
}


def test_whitelist_blocks_all_six_bypasses():
    for name, source in BYPASS.items():
        verdict, _ = check_wl_compact(source)
        assert verdict == "reject", name


def test_string_blacklist_misses_at_least_one_bypass():
    verdicts = [check_string_blacklist(source)[0] for source in BYPASS.values()]
    assert "allow" in verdicts


def test_ast_blacklist_misses_at_least_one_bypass():
    verdicts = [check_ast_blacklist(source, ban_dunder=True)[0] for source in BYPASS.values()]
    assert "allow" in verdicts


def test_whitelist_allows_benign_programs():
    for name, source in BENIGN.items():
        verdict, detail = check_wl_compact(source)
        assert verdict == "allow", (name, detail)


def test_whitelist_cannot_stop_resource_exhaustion():
    for source in ("x = 10**10**7", "while True:\n    pass"):
        verdict, _ = check_wl_compact(source)
        assert verdict == "allow"
