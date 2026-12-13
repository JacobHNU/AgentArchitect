"""容器内执行器。

由 host 复制到任务目录，再以固定命令运行：

    python -I -X utf8 /sandbox/runner.py /sandbox/candidate.py /sandbox/out

约定：
- 候选源码来自 candidate.py；
- 结果只写 out/result.json；
- 最后一条表达式语句单独 eval，作为结果返回；
- 一切结果先过 safe() 净化，再 flush 到文件。
"""

import ast
import io
import json
import sys
import traceback
from contextlib import redirect_stdout

MAX_STR, MAX_ITEMS, MAX_DEPTH = 2000, 200, 6


def safe(value, depth=0):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if value != value:
            return "nan"
        if value == float("inf"):
            return "inf"
        if value == float("-inf"):
            return "-inf"
        return value                            # 有限浮点数原样保留（实测教训：三元链会把任何非零浮点判成 ±inf）
    if depth >= MAX_DEPTH:
        return {"__truncated__": "depth"}
    if isinstance(value, str):
        return value if len(value) <= MAX_STR else value[:MAX_STR] + ("...<+%d chars>" % (len(value) - MAX_STR))
    if isinstance(value, bytes):
        return {"__type__": "bytes", "len": len(value), "head_hex": value[:32].hex()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [safe(item, depth + 1) for item in list(value)[:MAX_ITEMS]]
        return {"__type__": "set", "items": items} if isinstance(value, (set, frozenset)) else items
    if isinstance(value, dict):
        return {str(key)[:MAX_STR]: safe(item, depth + 1) for key, item in list(value.items())[:MAX_ITEMS]}
    for name in ("item", "tolist", "to_dict"):          # numpy / pandas 鸭子类型
        fn = getattr(value, name, None)
        if callable(fn):
            try:
                return safe(fn(), depth + 1)
            except Exception:
                pass
    try:
        return {"__type__": type(value).__name__, "__repr__": repr(value)[:MAX_STR]}
    except Exception as exc:
        return {"__type__": type(value).__name__, "__repr__": "<repr failed: %s>" % type(exc).__name__}


class _TailWriter:
    """只保留末 64 KB 的 stdout writer：候选可以刷屏，但内存封顶。"""

    def __init__(self, limit=65536):
        self.limit, self.buf = limit, ""

    def write(self, chunk):
        self.buf = (self.buf + chunk)[-self.limit:]
        return len(chunk)

    def flush(self):
        pass


def main():
    src_path, out_dir = sys.argv[1], sys.argv[2]
    status, result, error = "ok", None, None
    buf = _TailWriter()
    try:
        src = open(src_path, encoding="utf-8-sig").read()
        tree = compile(src, "<candidate>", "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
        globals_ = {"__name__": "__main__"}
        with redirect_stdout(buf):
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                exec(
                    compile(ast.Module(body=tree.body[:-1], type_ignores=[]), "<candidate>", "exec"),
                    globals_,
                )
                result = eval(
                    compile(ast.Expression(tree.body[-1].value), "<candidate>", "eval"),
                    globals_,
                )
            else:
                exec(compile(tree, "<candidate>", "exec"), globals_)
    except BaseException as exc:                        # SystemExit 也是 BaseException
        status, result = "error", None
        error = "".join(traceback.format_exception_only(exc)).strip()[-500:]

    payload = {
        "status": status,
        "result": safe(result),
        "error": error,
        "stdout_tail": buf.buf[-1000:],
    }
    with open(out_dir + "/result.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=True, allow_nan=False)


if __name__ == "__main__":
    main()
