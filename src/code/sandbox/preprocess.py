"""第10课 §8：候选源码预处理与指纹。

从模型回复中提取单段围栏代码，做 BOM / 缩进 / 换行归一化，
并生成检查、执行、验收共用的 sha256 指纹。
"""

from __future__ import annotations

import hashlib
import re
import textwrap

FENCE_RE = re.compile(r"```[ \t]*(?:python|py)?[ \t]*\r?\n(.*?)\r?\n```", re.S)


def clean_source(reply: str) -> tuple[str | None, str | None]:
    """从模型回复提取候选指令。返回 (源码, 错误码)；错误码为 None 表示成功。"""
    blocks = FENCE_RE.findall(reply)
    if len(blocks) > 1:
        return None, f"AMBIGUOUS_BLOCKS: 发现 {len(blocks)} 段围栏，host 不猜模型想跑哪段"
    src = blocks[0] if blocks else reply
    src = src.lstrip("\ufeff")          # str 带 BOM 会在 U+FEFF 上报语法错误
    src = textwrap.dedent(src)          # 模型爱给整体缩进
    src = src.replace("\r\n", "\n").replace("\r", "\n")
    if not src.strip():
        return None, "EMPTY_PROGRAM: 没有任何语句"
    return src, None


def fingerprint(src: str) -> str:
    """检查、执行、验收引用同一份文本的凭据：归一化字节的 sha256 前 12 位。"""
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]
