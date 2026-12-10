"""11 课：把一个会话的能力装进唯一的 ActionManager。

目录里只有两类 action（对应 notebook 2.2 的 Host 框图）：

- `workspace.read` / `workspace.write`：会话事实的读写（本地 action，
  闭包绑定到当前会话的 SessionRef，不直接 open 文件——持久化由 agent 在
  循环结束后原子完成）；
- `amap.*`：高德地图 MCP 工具，经 09 课的 MCPToolAdapter + register_server
  挂载；`AMAP_MAPS_API_KEY` 未配置时挂离线假 Server（fakes.amap_fake_client），
  并在 report.issues 里说明。

注意 `use_mcp` 的对应关系（notebook 3.3）：这里的 `mount_amap` 就是 Host 侧
"挂载"——先发现（tools/list）再注册（manager.register），不决定模型用不用。
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.sync import RefreshReport, register_server
from src.code.research_agent.contracts import Observation

from .contracts import SessionData, WorkspaceUpdate
from .fakes import amap_fake_client


@dataclass
class SessionRef:
    """当前会话的可变引用：workspace action 的闭包目标。

    同一会话被 SessionLock 串行化， therefore 一个进程内共享一个 ref 也是安全的；
    agent 在循环结束后把 ref.data / ref.meta 原子写回磁盘。
    """

    key: str
    data: SessionData
    user_text: str = ""


def build_manager(ref: SessionRef) -> ActionManager:
    """本地 action + （随后）amap 远程工具的唯一目录。"""
    manager = ActionManager()

    @manager.register(
        name="workspace.read",
        description="读取当前会话的全部已知事实（需求、方案、证据、待确认问题）。做任何决定前先读它。",
    )
    def workspace_read() -> dict:
        return ref.data.model_dump()

    @manager.register(
        name="workspace.write",
        description=(
            "把新事实写进会话：requirements 传字段字典（部分更新，如 {'budget': 5000}）；"
            "evidence_add 传 {'tool': ..., 'summary': ...} 追加工具证据；note_add 记录用户补充原话；"
            "pending_questions / asked_questions 整体替换。写完再继续。"
        ),
    )
    def workspace_write(
        requirements: dict[str, Any] | None = None,
        plan: dict[str, Any] | None = None,
        evidence_add: dict[str, Any] | None = None,
        note_add: str | None = None,
        pending_questions: list[str] | None = None,
        asked_questions: list[str] | None = None,
    ) -> Observation:
        try:
            update = WorkspaceUpdate(
                requirements=requirements,
                plan=plan,  # type: ignore[arg-type]
                evidence_add=evidence_add,
                note_add=note_add,
                pending_questions=pending_questions,
                asked_questions=asked_questions,
            )
        except ValueError as exc:
            return Observation(
                action_id="workspace.write", ok=False,
                error=f"invalid_update: {exc}", meta={"layer": "validation"},
            )
        data = ref.data
        if update.requirements:
            clean = {k: v for k, v in update.requirements.items() if v is not None}
            req = data.requirements.model_dump()
            req.update(clean)
            data.requirements = type(data.requirements).model_validate(req)
        if update.plan is not None:
            data.plan = update.plan
        if update.evidence_add is not None:
            data.add_evidence(update.evidence_add.tool, update.evidence_add.summary)
        if update.note_add:
            data.add_user_note(update.note_add)
        if update.pending_questions is not None:
            data.pending_questions = update.pending_questions
        if update.asked_questions is not None:
            data.asked_questions = update.asked_questions
        return Observation(
            action_id="workspace.write", ok=True,
            data={"saved": True, "requirements": data.requirements.model_dump()},
            meta={"tool": "workspace.write"},
        )

    return manager


async def make_amap_client_if_configured() -> Any:
    """按配置返回 amap MCP 客户端；未配置 key 时返回 None（调用方挂离线假件）。

    - `AMAP_MAPS_API_KEY` 存在：经 stdio 拉起真实 Server（命令可用
      `AMAP_MCP_COMMAND` 覆盖，JSON 数组格式），客户端保持常驻（keep_alive），
      供整个进程复用；调用方负责关闭；
    - 未配置：返回 None。
    """
    api_key = os.getenv("AMAP_MAPS_API_KEY", "").strip()
    if not api_key:
        return None
    command_env = os.getenv("AMAP_MCP_COMMAND", "").strip()
    command: list[str] = json.loads(command_env) if command_env else [
        "npx", "-y", "@amap/amap-maps-mcp-server",
    ]
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    env = dict(os.environ)
    env["AMAP_MAPS_API_KEY"] = api_key
    # fastmcp 的 StdioTransport 签名是 (command, args) 两个位置参数；
    # Windows 上 npx 是 .cmd 垫片，直接 spawn 会失败，需要经 cmd /c 启动
    if os.name == "nt" and command[0].lower().rstrip(".exe") in ("npx", "uvx"):
        command = ["cmd", "/c", *command]
    transport = StdioTransport(command[0], command[1:], env=env, keep_alive=True)
    client = Client(transport, mode="legacy", auto_initialize=False)
    await client.__aenter__()
    await client.initialize()
    return client


def default_amap_client_factory() -> Any:
    """离线默认：fakes 的假高德（进程内复用一个实例即可）。"""
    return amap_fake_client()


async def mount_amap(manager: ActionManager, client: Any, *, timeout: float = 30.0) -> RefreshReport:
    """把 client（真实或假）的工具清单登记进 ActionManager（发现 + 注册 = 挂载）。"""
    adapter = MCPToolAdapter("amap", client, timeout=timeout)
    report = await register_server(manager, adapter)
    return report


def workspace_root(default: Path | None = None) -> Path:
    """会话目录根：默认 outputs/feishu_sessions（outputs/ 已被 git 忽略）。"""
    root = Path(default) if default else Path(__file__).resolve().parents[3] / "outputs" / "feishu_sessions"
    root.mkdir(parents=True, exist_ok=True)
    return root


def run_mount(manager: ActionManager) -> RefreshReport:
    """同步包装：demo / main 里一次性挂载。"""
    return asyncio.run(mount_amap(manager))
