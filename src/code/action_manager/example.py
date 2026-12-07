"""07 完整样例：全局目录 + agent 只保存名称。

业务函数保持普通函数，注册与读取交给 ActionManager：

    manager（全局目录）
      ├── search
      ├── browse
      └── summarize

    RESEARCH_TOOL_NAMES = ["search", "browse"]
    WRITER_TOOL_NAMES = ["browse", "summarize"]

agent 只保存名称，运行时用 get_infos(names) 读取自己的工具说明。
"""

from __future__ import annotations

import asyncio
import json

from .manager import ActionManager

manager = ActionManager()

RESEARCH_TOOL_NAMES = ["search", "browse"]
WRITER_TOOL_NAMES = ["browse", "summarize"]
STEP_FETCH_NAMES = ["browse"]


@manager.register
async def search(query: str, limit: int = 5) -> dict:
    """搜索最近的科技新闻，返回标题和链接。"""
    items = [
        {"title": "OpenAI 发布 GPT-5.2", "url": "https://example.com/openai-gpt52"},
        {"title": "Rust 1.90 发布", "url": "https://example.com/rust-190"},
    ]
    return {"query": query, "limit": limit, "items": items[:limit]}


@manager.register
async def browse(url: str) -> dict:
    """读取指定 URL 的正文。"""
    await asyncio.sleep(0.01)
    return {
        "url": url,
        "content": "OpenAI 发布 GPT-5.2，推理与工具调用能力提升。",
    }


@manager.register
def summarize(items: list[str]) -> dict:
    """把一组资料整理成简报。"""
    return {"count": len(items), "summary": "；".join(items)}


async def main() -> None:
    print("== 全局目录 ==")
    print(manager.names())

    print("\n== 研究型 agent 的工具说明 ==")
    print(json.dumps(manager.get_infos(RESEARCH_TOOL_NAMES), ensure_ascii=False, indent=2))

    print("\n== 写作型 agent 的工具说明 ==")
    print(json.dumps(manager.get_infos(WRITER_TOOL_NAMES), ensure_ascii=False, indent=2))

    print("\n== 固定工作流步骤的工具说明 ==")
    print(json.dumps(manager.get_infos(STEP_FETCH_NAMES), ensure_ascii=False, indent=2))

    print("\n== 调用 search ==")
    observation = await manager.call("search", {"query": "openai"})
    print(observation.model_dump())

    print("\n== 调用 browse ==")
    observation = await manager.call(
        "browse", {"url": "https://example.com/openai-gpt52"}
    )
    print(observation.model_dump())

    print("\n== 调用 summarize（同步函数）==")
    observation = await manager.call("summarize", {"items": ["GPT-5.2", "Rust 1.90"]})
    print(observation.model_dump())

    print("\n== 参数缺失 ==")
    try:
        await manager.call("search", {"limit": 3})
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}")

    print("\n== 未知 action ==")
    try:
        await manager.call("delete_database", {})
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    asyncio.run(main())
