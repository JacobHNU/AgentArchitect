"""08 课：技术情报资料库 MCP Server。

模拟“另一个平台团队交付”的独立服务：

- 不 import 本仓库的任何 src.* 模块，依赖只有 fastmcp；
- 数据是写死的，不联网，保证实验结果可复现；
- 第一版只声明 Tools；Resources / Prompts 不在本课范围。

stdio Server 由 Client 按需拉起：手动运行它会一直等待 stdin，这是正常现象。
"""

from __future__ import annotations

from fastmcp import FastMCP

mcp = FastMCP("Tech Intelligence")

_FAKE_NEWS = [
    {"title": "OpenAI 发布 GPT-5.2", "url": "https://example.com/openai-gpt52"},
    {"title": "Rust 1.90 发布", "url": "https://example.com/rust-190"},
    {"title": "MCP 规范迎来更新", "url": "https://example.com/mcp-update"},
]


@mcp.tool
def search_news(query: str, days: int = 7) -> dict:
    """搜索最近 N 天的科技新闻，返回标题和链接。"""
    hits = [item for item in _FAKE_NEWS if query.lower() in item["title"].lower()]
    return {"query": query, "days": days, "items": hits[:5]}


@mcp.tool
def browse(url: str) -> dict:
    """读取指定 URL 的正文；只接受 http(s) 地址。"""
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"非法 URL：{url}")
    return {"url": url, "content": "OpenAI 发布 GPT-5.2，推理与工具调用能力提升。"}


if __name__ == "__main__":
    mcp.run()  # 默认 stdio
