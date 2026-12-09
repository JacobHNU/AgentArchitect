"""第10课 §4：三代名单过滤器的教学版本。

- 字符串黑名单：扫源码文本；
- AST 黑名单：看 Import 节点和危险名字；
- AST 白名单：只允许列出的节点 / 名字 / 属性。

它们只回答"是否放行"。绕过手法与资源耗尽说明：
名单过滤不是安全边界，真正的边界在独立执行环境（容器）。
"""

from __future__ import annotations

import ast
import re

from .checker import ALLOWED_NODES, SAFE_ATTRS, SAFE_NAMES


def parse(src: str):
    """公共入口：compile 一次拿语法树；解析失败统一返回 (None, reject)。"""
    try:
        tree = compile(src, "<candidate>", "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
    except SyntaxError as exc:
        return None, ("reject", f"SYNTAX_ERROR:{exc.msg}")
    except (ValueError, RecursionError, MemoryError) as exc:
        return None, ("reject", f"SOURCE_INVALID:{type(exc).__name__}")
    return tree, None


BAD_WORDS = ["os", "subprocess", "shutil", "socket", "eval", "exec", "open", "__import__"]
_WORD_RE = re.compile(r"\b(?P<w>" + "|".join(re.escape(w) for w in BAD_WORDS) + r")\b")


def check_string_blacklist(src: str):
    hits = _WORD_RE.findall(src)
    return ("reject", f"STR_BANNED_WORD x{len(hits)}: {sorted(set(hits))}") if hits else ("allow", "")


BAD_MODULES = {"os", "subprocess", "shutil", "socket"}
BAD_CALLS = {"eval", "exec", "open", "__import__"}
BAD_ATTRS = {"system", "popen", "kill", "remove", "unlink", "rmtree", "rename", "mkdir", "rmdir"}


def check_ast_blacklist(src: str, ban_dunder: bool = False):
    tree, err = parse(src)
    if err:
        return err
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hits += [alias.name for alias in node.names if alias.name.split(".")[0] in BAD_MODULES]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in BAD_MODULES:
            hits.append(node.module)
        elif isinstance(node, ast.Name) and node.id in BAD_CALLS:
            hits.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in BAD_ATTRS:
            hits.append("." + node.attr)
        if ban_dunder:
            if isinstance(node, ast.Name) and node.id.startswith("__"):
                hits.append(node.id)
            elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
                hits.append("." + node.attr)
    return ("reject", f"{sorted(set(hits))}") if hits else ("allow", "")


def check_wl_compact(src: str):
    """教学简化版白名单：WL_NODE + WL_NAME + WL_ATTR。

    绑定名（赋值 / for / 推导式目标、def 名）扁平收集后并入可见名；
    完整版（checker.py）再补字面量上限、防遮蔽内建与真正的作用域感知。
    """
    tree, err = parse(src)
    if err:
        return err
    hits, bound = [], set()
    for node in ast.walk(tree):
        if type(node) not in ALLOWED_NODES:
            hits.append(("WL_NODE", type(node).__name__))
        elif isinstance(node, (ast.FunctionDef, ast.Lambda)):
            bound.add(getattr(node, "name", "<lambda>"))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in SAFE_NAMES and node.id not in bound:
            hits.append(("WL_NAME", node.id))
        elif isinstance(node, ast.Attribute) and node.attr not in SAFE_ATTRS:
            hits.append(("WL_ATTR", "." + node.attr))
    return ("reject", f"{hits[:2]}") if hits else ("allow", "")
