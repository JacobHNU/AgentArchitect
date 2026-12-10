"""第 11 课第三章实测：真实接入高德地图 MCP Server（逐步检查器）。

    python -m src.code.feishu_agent.amap_check

检查步骤：
  1. .env 里的 AMAP_MAPS_API_KEY（只查存在，不打印值）；
  2. npx 拉起官方 @amap/amap-maps-mcp-server 并完成 initialize；
  3. tools/list → 经 09 课适配器登记进 ActionManager，打印工具清单；
  4. 调用天气工具（maps_weather，city=杭州）；
  5. 从清单里挑一个搜索类工具再调一次（证明"接入的是另一个团队维护的能力"）。

前置：在高德开放平台（https://lbs.amap.com）控制台创建应用、添加
"Web 服务"类型的 Key，写入 .env：AMAP_MAPS_API_KEY=你的key
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.sync import register_server


def find_env() -> Path | None:
    for base in (Path.cwd(), *Path.cwd().parents):
        candidate = base / ".env"
        if candidate.exists():
            return candidate
    return None


def step(title: str) -> None:
    print(f"\n── {title}")


async def main() -> int:
    # ---- 步骤 1：key ----
    step("步骤 1 / 5：检查 AMAP_MAPS_API_KEY")
    load_dotenv(find_env(), override=True)
    api_key = os.getenv("AMAP_MAPS_API_KEY", "").strip()
    if not api_key:
        print("  ✗ 未配置。请按以下步骤获取并写入 .env：")
        print("    1) 打开 https://lbs.amap.com → 控制台 → 应用管理 → 创建新应用")
        print("    2) 在应用里『添加 Key』，服务平台选择：Web 服务")
        print("    3) 在 .env 里加一行：AMAP_MAPS_API_KEY=你的key（不要提交到 git）")
        print("    4) 重跑本命令：python -m src.code.feishu_agent.amap_check")
        return 1
    print("  ✓ 已配置（值不打印）")

    # ---- 步骤 2：拉起真实 Server ----
    step("步骤 2 / 5：npx 拉起官方 @amap/amap-maps-mcp-server 并 initialize")
    from src.code.feishu_agent.tools import make_amap_client_if_configured

    try:
        client = await make_amap_client_if_configured()
    except Exception as exc:
        print(f"  ✗ 启动失败：{type(exc).__name__}: {str(exc)[:200]}")
        print("    常见原因：")
        print("    - npm 网络不通 → 先手动 `npx -y @amap/amap-maps-mcp-server` 看下载报错，")
        print("      或设镜像：npm config set registry https://registry.npmmirror.com")
        print("    - 命令覆盖：.env 设 AMAP_MCP_COMMAND=[\"npx\",\"-y\",\"@amap/amap-maps-mcp-server\"]")
        return 1
    if client is None:  # 理论上不会走到（key 已存在）
        print("  ✗ 客户端创建失败")
        return 1
    print("  ✓ stdio 连接已建立，initialize 完成")

    try:
        # ---- 步骤 3：发现并登记工具 ----
        step("步骤 3 / 5：tools/list → 注册进 ActionManager")
        manager = ActionManager()
        adapter = MCPToolAdapter("amap", client, timeout=60)
        report = await register_server(manager, adapter)
        print("  ✓", json.dumps(report.summary(), ensure_ascii=False))
        for info in manager.get_infos(manager.names()):
            print(f"    - {info['name']}: {info['description'][:50]}")

        # ---- 步骤 4：天气 ----
        step("步骤 4 / 5：调用 maps_weather（city=杭州）")
        weather_name = next(
            (name for name in manager.names() if "weather" in name), None
        )
        if weather_name is None:
            print("  ✗ Server 未提供天气工具：", manager.names())
            return 1
        obs = await manager.call(weather_name, {"city": "杭州"})
        print("  ok =", obs.ok, "|", (obs.error or json.dumps(obs.data, ensure_ascii=False))[:300])

        # ---- 步骤 5：搜索类工具再调一次 ----
        step("步骤 5 / 5：调用一个搜索类工具（按其 inputSchema 填必填参数）")
        search_name = next(
            (name for name in manager.names()
             if any(k in name for k in ("text_search", "search_poi", "around_search", "poi"))),
            None,
        )
        if search_name is None:
            print("  - 未找到搜索类工具，跳过（清单见步骤 3）")
            return 0
        schema = manager.get_infos([search_name])[0]["parameters"]
        required = schema.get("required", [])
        candidates = {"keywords": "杭州 团建", "city": "杭州",
                      "origin": "上海", "destination": "杭州",
                      "address": "杭州", "location": "120.15507,30.274085"}
        arguments = {name: candidates[name] for name in required if name in candidates}
        print(f"  → {search_name} {json.dumps(arguments, ensure_ascii=False)}")
        obs = await manager.call(search_name, arguments)
        print("  ok =", obs.ok, "|", (obs.error or json.dumps(obs.data, ensure_ascii=False))[:400])
        return 0
    finally:
        await client.__aexit__(None, None, None)
        print("\n（已关闭与高德 Server 的连接）")


def main_entry() -> int:
    try:
        return asyncio.run(main())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main_entry())
