"""第10课 §8：生产形态的 AST 白名单检查器。

五条规则：
- WL_NODE：只允许列出的语法节点；
- WL_NAME：名字必须来自安全内建或当前作用域绑定；
- WL_ATTR：属性必须在安全属性白名单；
- WL_LITERAL_SIZE：直接写出的字符串 / 字节字面量不超过 4096；
- WL_BIND_BUILTIN：禁止给白名单之外的内建名赋值。

检查只决定"是否放行"，不是安全边界；资源耗尽与停机问题交给沙盒。
"""

from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass, field
from types import CodeType


@dataclass
class Hit:
    rule_id: str
    message: str
    lineno: int          # 1 基
    col_offset: int      # 0 基，UTF-8 字节偏移（不是字符下标）
    segment: str


@dataclass
class Report:
    checker: str
    verdict: str                       # "allow" | "reject"
    hits: list[Hit] = field(default_factory=list)
    error: str | None = None


ALLOWED_NODES = frozenset({
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.AnnAssign, ast.FunctionDef,
    ast.Return, ast.If, ast.For, ast.While, ast.Break, ast.Continue, ast.Pass, ast.Assert,
    ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare, ast.Call, ast.Constant, ast.Name,
    ast.Attribute, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Subscript, ast.Slice,
    ast.Lambda, ast.IfExp, ast.NamedExpr, ast.ListComp, ast.SetComp, ast.DictComp,
    ast.GeneratorExp, ast.Starred, ast.JoinedStr, ast.FormattedValue,
    ast.Load, ast.Store, ast.comprehension, ast.keyword, ast.arguments, ast.arg,
} | set(ast.operator.__subclasses__()) | set(ast.unaryop.__subclasses__())
  | set(ast.boolop.__subclasses__()) | set(ast.cmpop.__subclasses__()))

SAFE_NAMES = frozenset({
    "print", "len", "range", "enumerate", "zip", "map", "filter", "reversed", "sorted",
    "sum", "min", "max", "abs", "round", "divmod", "pow", "isinstance", "repr", "chr",
    "ord", "iter", "next", "int", "float", "str", "bool", "bytes", "list", "tuple",
    "dict", "set", "frozenset", "all", "any",
})

SAFE_ATTRS = frozenset({
    "append", "extend", "insert", "pop", "remove", "clear", "copy", "count", "index",
    "sort", "reverse", "keys", "values", "items", "get", "update", "setdefault",
    "popitem", "add", "discard", "union", "intersection", "difference", "issubset",
    "issuperset", "isdisjoint", "split", "rsplit", "splitlines", "join", "strip",
    "lstrip", "rstrip", "lower", "upper", "title", "capitalize", "replace",
    "startswith", "endswith", "find", "rfind", "isdigit", "isalpha", "isalnum",
    "isnumeric", "isdecimal", "isspace", "encode", "decode", "hex", "bit_length",
    "is_integer", "to_bytes", "from_bytes",
})

SHADOW_BANNED = frozenset(dir(builtins)) - SAFE_NAMES   # 给这些内建名赋值一律拒绝

_NESTED = (ast.FunctionDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def parse_candidate(src: str) -> tuple[ast.Module | None, Report | None]:
    """用 compile(..., PyCF_ONLY_AST, dont_inherit=True) 解析候选源码。

    不用 ast.parse：后者会继承调用方的 from __future__ 标志，
    在 notebook 里可能把模型写的合法代码误判。
    """
    try:
        tree = compile(src, "<candidate>", "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
    except SyntaxError as exc:
        return None, Report(
            "ast_whitelist", "reject", [],
            f"SYNTAX_ERROR:{exc.msg}|line={exc.lineno}|offset={exc.offset}",
        )
    except (ValueError, RecursionError, MemoryError) as exc:
        return None, Report(
            "ast_whitelist", "reject", [],
            f"SOURCE_INVALID:{type(exc).__name__}",
        )
    return tree, None


def _hit(rule_id: str, message: str, src: str, node: ast.AST) -> Hit:
    lineno = getattr(node, "lineno", -1)
    segment = ast.get_source_segment(src, node) if lineno >= 0 else None
    return Hit(
        rule_id,
        message,
        lineno,
        getattr(node, "col_offset", -1),
        (segment or "")[:40],
    )


def _arg_names(args: ast.arguments) -> set[str]:
    names = {x.arg for x in args.posonlyargs + args.args + args.kwonlyargs}
    names |= {args.vararg.arg} if args.vararg else set()
    names |= {args.kwarg.arg} if args.kwarg else set()
    return names


def _bound_names(nodes: list[ast.AST]) -> set[str]:
    """本作用域绑定的名字：赋值目标、for 目标、def 名。不下钻嵌套作用域。"""
    names: set[str] = set()
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef):
            names.add(node.name)
            continue
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        stack.extend(ast.iter_child_nodes(node))
    return names


def _check_names(nodes: list[ast.AST], visible: set[str], src: str, hits: list[Hit]) -> None:
    visible = visible | _bound_names(nodes)
    stack = list(nodes)
    while stack:
        node = stack.pop()

        if isinstance(node, ast.FunctionDef):
            outer = node.decorator_list + list(node.args.defaults)
            outer += [d for d in node.args.kw_defaults if d is not None]
            outer += [
                x.annotation
                for x in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                if x.annotation
            ]  # 三类形参的注解都在 def 时求值
            if node.returns:
                outer.append(node.returns)
            _check_names(outer, visible, src, hits)
            _check_names(node.body, visible | _arg_names(node.args), src, hits)
            continue

        if isinstance(node, ast.Lambda):
            _check_names(node.args.defaults, visible, src, hits)
            _check_names([node.body], visible | _arg_names(node.args), src, hits)
            continue

        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            _check_names([node.generators[0].iter], visible, src, hits)  # 首个迭代对象在外层求值
            targets = {
                x.id
                for generator in node.generators
                for x in ast.walk(generator.target)
                if isinstance(x, ast.Name)
            }
            inner = [x for generator in node.generators for x in generator.ifs]
            inner += [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            inner += [generator.iter for generator in node.generators[1:]]
            _check_names(inner, visible | targets, src, hits)
            continue

        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in SAFE_NAMES and node.id not in visible:
            hits.append(_hit("WL_NAME", f"名称 {node.id!r} 不在白名单", src, node))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in SHADOW_BANNED:
            hits.append(_hit("WL_BIND_BUILTIN", f"给内建名 {node.id!r} 赋值（会遮蔽内建）", src, node))
        elif isinstance(node, ast.Attribute) and node.attr not in SAFE_ATTRS:
            hits.append(_hit("WL_ATTR", f"属性 .{node.attr} 不在白名单", src, node))

        stack.extend(ast.iter_child_nodes(node))


def check_ast_whitelist(src: str) -> Report:
    """执行五条规则，返回可解释的检查报告。"""
    tree, err = parse_candidate(src)
    if err is not None:
        return err
    if not tree.body:
        return Report("ast_whitelist", "reject", [], "EMPTY_PROGRAM")

    hits: list[Hit] = []
    for node in ast.walk(tree):                 # 第一遍：节点类型 + 字面量大小
        if type(node) not in ALLOWED_NODES:
            hits.append(_hit("WL_NODE", f"不允许的语法节点 {type(node).__name__}", src, node))
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and len(node.value) > 4096:
            hits.append(_hit("WL_LITERAL_SIZE", f"字面量长度 {len(node.value)} 超过 4096", src, node))

    _check_names(tree.body, set(), src, hits)   # 第二遍：名字与属性（按作用域）
    hits.sort(key=lambda hit: (hit.lineno, hit.col_offset))
    return Report("ast_whitelist", "allow" if not hits else "reject", hits)


def check_and_compile(src: str) -> tuple[CodeType | None, Report]:
    """白名单通过后继续编译到字节码，抓出 AST 阶段查不出的作用域错误。"""
    report = check_ast_whitelist(src)
    if report.verdict != "allow":
        return None, report

    tree, err = parse_candidate(src)
    if err is not None:
        return None, err

    try:
        code = compile(tree, "<candidate>", "exec", dont_inherit=True)
    except SyntaxError as exc:
        return None, Report(
            "ast_whitelist", "reject", [],
            f"COMPILE_ERROR:{exc.msg}|line={exc.lineno}|offset={exc.offset}",
        )
    return code, report
