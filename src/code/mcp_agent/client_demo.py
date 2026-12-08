"""09 课 E5 / E3 / E7：真实 fastmcp 联调 + 错误分层 + 失效演示。

一条命令看完整 Host 侧闭环：

    python -m src.code.mcp_agent.client_demo

流程：拉起两个 stdio Server → tools/list 适配成 ActionSpec → 注册进 ActionManager
→ 统一调用 manager.call → 四层错误映射 → 连接断开后工具被标记为不可用。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from src.code.action_manager.manager import ActionManager

from .adapter import MCPToolAdapter
from .sync import palette_names, refresh_server, register_server

SERVER_FILE = Path(__file__).with_name("server.py")
NOTES_FILE = Path(__file__).with_name("notes_server.py")


def make_client(server_file: Path) -> Client:
    """把一个 Server 文件拉成 stdio 子进程；initialize 显式发生（见 8.4）。"""
    transport = StdioTransport(command=sys.executable, args=[str(server_file)], keep_alive=False)
    return Client(transport, mode="legacy", auto_initialize=False)


def show(title: str, payload: Any) -> None:
    print(f"\n== {title} ==")
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def slim(observation) -> dict:
    """只看映射关心的字段。"""
    return {
        "ok": observation.ok,
        "error": observation.error,
        "layer": observation.meta.get("layer"),
        "retryable": observation.meta.get("retryable"),
        "data_keys": sorted(observation.data) if isinstance(observation.data, dict) else None,
        "injection_suspected": observation.meta.get("injection_suspected"),
    }


async def run() -> None:
    # 唯一的能力目录：本地 action 与远程工具都在这里
    manager = ActionManager()
    client_a, client_b = make_client(SERVER_FILE), make_client(NOTES_FILE)

    async with client_a as technews, client_b as notes:
        await technews.initialize()
        await notes.initialize()

        # E5：两个 Server 的 tools/list → 适配成 ActionSpec → 注册进同一个 ActionManager
        report_a = await register_server(manager, MCPToolAdapter("technews", technews))
        report_b = await register_server(manager, MCPToolAdapter("notes", notes))
        show("E5：注册结果", [report_a.summary(), report_b.summary()])
        show("目录：Server 状态", manager.servers())
        show("目录：全部名称", manager.names())

        # E1：远程工具就是 07 的 ActionSpec
        show("technews.search_news 的模型视图", manager.get_infos("technews.search_news"))
        spec = manager.get("technews.save_report")
        show(
            "technews.save_report 的四项",
            {
                "name": spec.name,
                "description": spec.description,
                "args（Server 原样的 inputSchema）": spec.parameters,
                "func": getattr(spec.func, "__name__", type(spec.func).__name__),
                "read_only": spec.read_only,
            },
        )

        # 9.3：刷新差异报告（定义没有变 → 全部 unchanged）
        report = await refresh_server(manager, MCPToolAdapter("technews", technews))
        show("刷新差异", report.summary())

        # E5 / 9.5：模型只看当前 agent 的 palette；权限过滤在召回之前
        allowed = {"technews.search_news", "technews.browse", "notes.search_notes"}
        palette = manager.get_infos(palette_names(manager, allowed=allowed))
        show("研究 agent 的 palette（不含写工具）", [item["name"] for item in palette])
        show("写工具（需要审批）", sorted(manager.write_names()))

        # 9.4：成功映射；输出带来源与不可信标记
        ok = await manager.call("technews.search_news", {"query": "mcp"})
        show("成功：search_news → Observation", slim(ok))
        show(
            "正文里的“指令样”文本只是数据",
            ok.data["items"][0]["content"] if ok.data else None,
        )

        # 9.4：四层错误里的三层
        show("应用校验层：缺少 query", slim(await manager.call("technews.search_news", {"days": 3})))
        show("工具执行层：browse 非法 URL", slim(await manager.call("technews.browse", {"url": "not-a-url"})))
        saved = await manager.call(
            "technews.save_report",
            {"title": "MCP 日报", "content": "GPT-5.2 发布；MCP 规范更新"},
        )
        show("写工具成功（审批在 agent_demo 中演示）", slim(saved))

    # E7：连接已经关闭 → 传输层错误 → notes 的全部工具在目录里被标记为不可用
    offline = await manager.call("notes.search_notes", {"query": "审批"})
    show("传输层：连接已关闭", slim(offline))
    show("再次调用同一工具", slim(await manager.call("notes.search_notes", {"query": "审批"})))
    show("目录：Server 状态（notes 已下线）", manager.servers())
    show("下线后的 palette", palette_names(manager))

    # 与 07 一致：未知名称直接 KeyError，不寻找相似工具
    try:
        await manager.call("technews.delete_everything", {})
    except KeyError as exc:
        print(f"\n未知名称 → KeyError: {exc}")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
