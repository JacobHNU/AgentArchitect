"""09 课：把 MCP Server 的工具同步进 ActionManager——登记、刷新、失效、挂载视图。

08 课解决了“Client 能调通 Server”；本课回答 Host 还缺什么：

- 登记：tools/list → 适配 → `manager.register`，远程工具与本地 action 同在一个目录；
- 命名空间：远程工具一律是 `{server}.{tool}`，重名由 register 拒绝；
- 刷新与失效：清单会变、Server 会下线，用 ActionManager 的可用性标记跟上；
- 可见性：palette 只是一组名称，权限过滤发生在任何召回 / 排序之前；
- 统一调用：本地与远程都走 `manager.call`，都返回 Observation。

这里没有“另一个目录”：本模块只是一组把 Server 同步进 ActionManager 的函数。

fail-fast 与 07 保持一致：未知名称、名称冲突、重复登记都是配置错误，直接抛错；
Server 下线、工具被移除是运行时状态，收敛为失败的 Observation 交给循环处理。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from src.code.action_manager.manager import ActionManager, ActionSpec
from src.code.research_agent.contracts import ActionCall, Observation

from .adapter import MCPToolAdapter


@dataclass
class RefreshReport:
    """一次登记 / 刷新的结果：新增、移除、变更，以及 Server 当前状态。"""

    server: str
    status: str  # "available" | "unavailable"
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    unavailable_reason: str | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "server": self.server,
            "status": self.status,
            "added": self.added,
            "removed": self.removed,
            "changed": self.changed,
            "unchanged": len(self.unchanged),
            "issues": self.issues,
            "unavailable_reason": self.unavailable_reason,
        }


# ---------------------------------------------------------------- 登记 / 刷新


async def register_server(
    manager: ActionManager, adapter: MCPToolAdapter
) -> RefreshReport:
    """把一个 Server 的工具注册进 ActionManager。已登记的 Server 用 refresh_server 刷新。"""
    server = adapter.server
    if _known(manager, server):
        raise ValueError(f"Server 已登记: {server}（请用 refresh_server 刷新）")
    return await _sync(manager, adapter, failure="connect_failed")


async def refresh_server(
    manager: ActionManager, adapter: MCPToolAdapter
) -> RefreshReport:
    """重新拉取 tools/list 并做差异对比；拉取失败则把该 Server 标记为不可用。"""
    return await _sync(manager, adapter, failure="refresh_failed")


def register_specs(
    manager: ActionManager, specs: list[ActionSpec]
) -> RefreshReport:
    """离线登记：不经网络，直接把一组适配好的 ActionSpec 注册进 manager（实验用）。"""
    if not specs:
        raise ValueError("没有可登记的 ActionSpec")
    servers = {spec.server for spec in specs}
    if len(servers) != 1 or None in servers:
        raise ValueError("specs 必须来自同一个 Server")
    server = specs[0].server
    if _known(manager, server):
        raise ValueError(f"Server 已登记: {server}（请用 refresh_server 刷新）")
    return _install(manager, server, specs)


async def _sync(
    manager: ActionManager, adapter: MCPToolAdapter, *, failure: str
) -> RefreshReport:
    server = adapter.server
    try:
        # 传输层失败的回调接到 manager：连接断了，就把该 Server 的工具标记为不可用
        specs = await adapter.load(on_transport_error=manager.mark_server_unavailable)
    except Exception as exc:
        reason = f"{failure}: {type(exc).__name__}: {exc}"
        if _known(manager, server):
            manager.mark_server_unavailable(server, reason)
        return RefreshReport(
            server=server, status="unavailable", unavailable_reason=reason
        )
    return _install(manager, server, specs)


def _install(
    manager: ActionManager, server: str, specs: list[ActionSpec]
) -> RefreshReport:
    old = {name: manager.get(name) for name in manager.names(server=server)}
    _check_conflicts(manager, server, specs)  # 全部校验通过才写入：失败不留半成品

    report = RefreshReport(server=server, status="available")
    new_names: set[str] = set()
    for spec in specs:
        previous = old.get(spec.name)
        if not spec.description:
            report.issues.append(f"missing_description: {spec.name}")
        new_names.add(spec.name)
        if previous is None:
            report.added.append(spec.name)
        elif _signature(previous) != _signature(spec):
            report.changed.append(spec.name)
        else:
            report.unchanged.append(spec.name)
        # 每个工具都重新绑定到这次的连接上：定义没变，连接可能已经换了（重连后刷新）
        _write(manager, spec, replace=previous is not None)

    if old or specs:
        # 一次成功的 tools/list 证明 Server 在线：它的全部工具恢复可用
        manager.mark_server_available(server)
    for name in old:
        if name not in new_names:
            # Server 不再提供该工具：保留条目但标记不可用，避免旧提案变成 KeyError
            manager.mark_unavailable(name, "removed_by_server")
            report.removed.append(name)
    return report


def _known(manager: ActionManager, server: str) -> bool:
    return any(item["server"] == server for item in manager.servers())


def _find(manager: ActionManager, name: str) -> ActionSpec | None:
    try:
        return manager.get(name)
    except KeyError:
        return None


def _signature(spec: ActionSpec) -> tuple:
    """判断“定义有没有变”：描述、参数 schema、读写注解。func 是每次新生成的闭包，不参与比较。"""
    return (
        spec.description,
        json.dumps(spec.parameters, sort_keys=True, ensure_ascii=False),
        spec.read_only,
    )


def _write(manager: ActionManager, spec: ActionSpec, *, replace: bool) -> None:
    manager.register(
        spec.func,
        name=spec.name,
        description=spec.description,
        schema=spec.schema,
        source=spec.source,
        server=spec.server,
        read_only=spec.read_only,
        replace=replace,
    )


def _check_conflicts(
    manager: ActionManager, server: str, specs: list[ActionSpec]
) -> None:
    seen: set[str] = set()
    for spec in specs:
        if spec.name in seen:
            raise ValueError(f"Server {server} 重复声明工具: {spec.name}")
        seen.add(spec.name)
        existing = _find(manager, spec.name)
        if existing is None or existing.server == server:
            continue  # 同一 Server 的刷新：走替换
        owner = "本地 action" if existing.server is None else f"Server {existing.server} 的工具"
        raise ValueError(f"远程工具与{owner}重名: {spec.name}（Server {server}）")


# ---------------------------------------------------------------- 挂载视图


def palette_names(
    manager: ActionManager,
    *,
    allowed: set[str] | None = None,
    servers: list[str] | None = None,
) -> list[str]:
    """挂载给模型的名称清单；agent 再用 `manager.get_infos(names)` 读取模型视图。

    这就是 07 的“动态装载”：agent 只保存一组名称。

    - 不可用的 action 不进入 palette（模型不该选一个下线的 Server）；
    - `allowed` 是权限过滤，发生在任何召回 / 排序之前；
    - `servers` 用于按领域 / Server 路由：只挂相关 Server 的工具，本地 action 始终保留。
    """
    names = []
    for name in manager.names(available_only=True):
        if allowed is not None and name not in allowed:
            continue
        server = manager.get(name).server
        if servers is not None and server is not None and server not in servers:
            continue
        names.append(name)
    return names


# ---------------------------------------------------------------- 接进 ReAct 回路


class ManagerDispatcher:
    """把 ActionManager 接进 06 课的 run_loop：循环只需要 `execute(call) -> Observation`。

    远程写工具的审批暂停 / 恢复 / 拒绝由 06 的 ApprovalPolicy 负责，
    它发生在分发之前，与工具是本地还是远程无关。
    """

    def __init__(self, manager: ActionManager):
        self.manager = manager

    async def execute(self, call: ActionCall) -> Observation:
        observation = await self.manager.call(call.name, call.arguments)
        observation.action_id = call.action_id
        return observation


__all__ = [
    "ManagerDispatcher",
    "RefreshReport",
    "palette_names",
    "refresh_server",
    "register_server",
    "register_specs",
]
