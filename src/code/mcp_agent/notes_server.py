"""09 课：研究笔记 MCP Server——第二个独立团队交付的 Server。

用来演示多 Server 场景：

- 与技术情报库（server.py）是两个独立进程、独立发布节奏；
- 工具名 `add_note` 与情报库的 `save_report` 都是写操作；
- Host 用命名空间 `notes.*` 与 `technews.*` 区分来源，再把它们合并进一个目录。

不 import 本仓库的任何 src.* 模块，依赖只有 fastmcp。
"""

from __future__ import annotations

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

mcp = FastMCP("Research Notes")

_NOTES = [
    {"id": "n1", "text": "工具注解 readOnlyHint 只对可信 Server 有意义"},
    {"id": "n2", "text": "远程写工具必须复用审批暂停 / 恢复机制"},
]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_notes(query: str) -> dict:
    """按关键词检索研究笔记，返回编号和正文。"""
    hits = [n for n in _NOTES if query.lower() in n["text"].lower()]
    return {"query": query, "items": hits}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def add_note(text: str) -> dict:
    """新增一条研究笔记；这是写操作，调用前需要审批。"""
    return {"saved": True, "id": f"n{len(_NOTES) + 1}", "text": text}


if __name__ == "__main__":
    mcp.run()  # 默认 stdio
