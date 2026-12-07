"""08 课：最小联调——一条命令跑通三步闭环。

运行：

    python -m src.code.mcp_intelligence.main

输出四段：initialize → tools/list → 成功调用 → 失败调用。
"""

from __future__ import annotations

import asyncio
import json

from .client import call_tool, initialize, list_tool_infos, make_client


async def run() -> None:
    client = make_client()
    async with client:
        info = await initialize(client)
        print("== 1. initialize ==")
        print(json.dumps(info, ensure_ascii=False, indent=2))

        infos = await list_tool_infos(client)
        print("\n== 2. tools/list ==")
        for item in infos:
            params = list(item["parameters"].get("properties", {}))
            print(f"- {item['name']}: {item['description']} 参数: {params}")
        names = [item["name"] for item in infos]

        print("\n== 3. tools/call：search_news（成功）==")
        observation = await call_tool(client, "search_news", {"query": "openai"}, names)
        print(observation.model_dump())

        print("\n== 4. tools/call：browse（非法 URL，工具执行失败）==")
        failed = await call_tool(client, "browse", {"url": "not-a-url"}, names)
        print(failed.model_dump())


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
