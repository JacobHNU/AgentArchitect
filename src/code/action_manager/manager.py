"""07：最小 Action Manager。

把普通 Python 函数纳入统一目录：

- 注册：`register(name, description, func)` 或 `@manager.register(...)`
- 读取：`get(name)` / `get_many(names)` / `get_infos(names)`
- 调用：`await manager.call(name, arguments) -> Observation`

最小数据模型只有四项：name、description、args、func。
权限、版本、副作用等治理字段留到后续课程扩展。

09 课（MCP 接入）在本类上做了向后兼容的扩展，四项核心与原有行为不变：

- 注册远程工具：`register(..., schema=..., source=..., server=..., read_only=...)`，
  参数格式用 Server 原样的 JSON Schema，不再推导 pydantic 模型；
- 刷新：`replace=True` 允许替换同名定义；
- 可用性：`mark_unavailable` / `mark_server_unavailable` / `mark_server_available`，
  不可用的 action 留在目录里，调用时返回失败的 Observation；
- 调用：func 直接返回 Observation 时原样透传（远程调用桥已经分好层）。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, replace
from typing import Any, Callable, get_type_hints

from pydantic import BaseModel, ConfigDict, create_model

from src.code.research_agent.contracts import Observation

ActionFunc = Callable[..., Any]


def build_args_model(func: ActionFunc) -> type[BaseModel]:
    """从函数签名推导 pydantic 参数模型。

    规则：
    - 跳过 *args / **kwargs；
    - 有默认值的参数不是必填；
    - 额外字段禁止（extra="forbid"），避免模型传错参数被静默忽略。
    """
    signature = inspect.signature(func)
    try:
        hints = get_type_hints(func)
    except Exception:
        hints = {}

    fields: dict[str, tuple[Any, Any]] = {}
    for name, parameter in signature.parameters.items():
        if parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        annotation = hints.get(name, parameter.annotation)
        if annotation is inspect.Parameter.empty:
            annotation = Any
        default = (
            ...
            if parameter.default is inspect.Parameter.empty
            else parameter.default
        )
        fields[name] = (annotation, default)

    model_name = f"{func.__name__.title().replace('_', '')}Args"
    return create_model(
        model_name,
        __config__=ConfigDict(extra="forbid"),
        **fields,
    )


@dataclass(frozen=True)
class ActionSpec:
    """一项 action 的描述：四项核心 + 可选的来源与可用性信息。"""

    name: str
    description: str
    args_model: type[BaseModel] | None
    func: ActionFunc
    # 以下都是可选项；本地 action 保持默认值
    schema: dict[str, Any] | None = None  # Server 原样的 inputSchema（远程工具）
    source: str = "local"  # 能力来源："local" | "mcp"
    server: str | None = None  # 来源 Server，也是名称里的命名空间前缀
    read_only: bool | None = None  # 来自 MCP annotations.readOnlyHint；None 表示未声明
    available: bool = True
    unavailable_reason: str | None = None

    @property
    def parameters(self) -> dict[str, Any]:
        """给模型看的参数格式：pydantic 模型生成的 JSON Schema，或 Server 原样的 inputSchema。"""
        if self.args_model is not None:
            return self.args_model.model_json_schema()
        return self.schema or {}

    def model_view(self) -> dict[str, Any]:
        """给模型看的信息：只有说明和参数，不包含 func。"""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ActionManager:
    def __init__(self) -> None:
        self._actions: dict[str, ActionSpec] = {}
        # 来源 Server → (是否可用, 不可用原因)；本地 action 不计入
        self._server_status: dict[str, tuple[bool, str | None]] = {}

    def register(
        self,
        func: ActionFunc | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        args: type[BaseModel] | None = None,
        schema: dict[str, Any] | None = None,
        source: str = "local",
        server: str | None = None,
        read_only: bool | None = None,
        replace: bool = False,
    ):
        """注册一项 action。

        本地函数：
        - `manager.register(search)`；
        - `@manager.register` / `@manager.register(name=..., description=...)`。

        远程工具（09 课，由适配层调用）：
        - `manager.register(remote, name="technews.search_news", description=...,
           schema=input_schema, source="mcp", server="technews", read_only=True)`。

        归一规则：
        - 没传 name：使用函数名；
        - 没传 description：使用函数 docstring；
        - 没传 args：从函数签名推导；显式传入时字段必须与函数参数一一对应；
        - 传了 schema：参数格式直接用这份 JSON Schema（Server 原样的 inputSchema），
          不再推导 pydantic 模型，参数校验由 func 自己完成；
        - `replace=True`：允许替换同名定义（刷新远程工具时使用）。
        """
        if func is None:

            def decorator(target: ActionFunc) -> ActionFunc:
                self.register(
                    target,
                    name=name,
                    description=description,
                    args=args,
                    schema=schema,
                    source=source,
                    server=server,
                    read_only=read_only,
                    replace=replace,
                )
                return target

            return decorator

        if not callable(func):
            raise TypeError("func 必须可调用")

        resolved_name = (name or func.__name__).strip()
        if not resolved_name:
            raise ValueError("action name 不能为空")
        existing = self._actions.get(resolved_name)
        if existing is not None and not replace:
            raise ValueError(f"action 已存在: {resolved_name}")

        resolved_description = (description or inspect.getdoc(func) or "").strip()
        if not resolved_description and source == "local":
            # 本地函数必须有描述；远程工具的描述由 Server 负责，Host 不补写
            raise ValueError(
                f"action {resolved_name} 缺少 description，且函数没有 docstring"
            )

        resolved_model: type[BaseModel] | None = None
        if schema is None:
            resolved_model = args or build_args_model(func)
            self._validate_args_match(func, resolved_model)

        self._actions[resolved_name] = ActionSpec(
            name=resolved_name,
            description=resolved_description,
            args_model=resolved_model,
            func=func,
            schema=schema,
            source=source,
            server=server,
            read_only=read_only,
        )
        if server is not None:
            self._server_status.setdefault(server, (True, None))
        return func

    action = register

    @staticmethod
    def _parameter_names(func: ActionFunc) -> set[str]:
        signature = inspect.signature(func)
        return {
            name
            for name, parameter in signature.parameters.items()
            if parameter.kind
            not in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            )
        }

    def _validate_args_match(
        self,
        func: ActionFunc,
        args_model: type[BaseModel],
    ) -> None:
        expected = self._parameter_names(func)
        actual = set(args_model.model_fields)
        if expected != actual:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            raise ValueError(
                f"args 与函数参数不一致: missing={missing} extra={extra}"
            )

    def get(self, name: str) -> ActionSpec:
        try:
            return self._actions[name]
        except KeyError as exc:
            raise KeyError(f"未注册的 action: {name}") from exc

    def get_many(self, names: list[str]) -> list[ActionSpec]:
        return [self.get(name) for name in names]

    def get_infos(self, names: str | list[str]) -> list[dict[str, Any]]:
        """按指定名称读取模型可见信息。

        - 单个名称传 `"search"`，一组名称传 `["search", "browse"]`；
        - 统一返回列表，模型视图只含 name / description / parameters；
        - 未注册名称直接抛 `KeyError`，这属于 agent 配置错误，应尽早暴露。
        """
        if isinstance(names, str):
            specs = [self.get(names)]
        else:
            specs = self.get_many(names)
        return [spec.model_view() for spec in specs]

    def names(
        self,
        *,
        available_only: bool = False,
        server: str | None = None,
    ) -> list[str]:
        """目录里的全部名称（按注册顺序）；可按可用性或来源 Server 过滤。"""
        return [
            name
            for name, spec in self._actions.items()
            if (not available_only or spec.available)
            and (server is None or spec.server == server)
        ]

    def __len__(self) -> int:
        return len(self._actions)

    # ---------------------------------------------------------------- 可用性
    # 条目留在目录里，只改标记：模型拿着旧提案调用时得到失败的 Observation，
    # 而不是 KeyError。

    def mark_unavailable(self, name: str, reason: str) -> None:
        """把一项 action 标记为不可用（如 Server 已移除该工具）。"""
        spec = self.get(name)
        self._actions[name] = replace(spec, available=False, unavailable_reason=reason)

    def mark_available(self, name: str) -> None:
        """恢复一项 action 的可用状态。"""
        spec = self.get(name)
        self._actions[name] = replace(spec, available=True, unavailable_reason=None)

    def mark_server_unavailable(self, server: str, reason: str) -> None:
        """某个来源 Server 下线：它的全部 action 一起标记为不可用，直到恢复。"""
        if server not in self._server_status:
            raise KeyError(f"未登记的 Server: {server}")
        self._server_status[server] = (False, reason)
        self._set_server_available(server, False, reason)

    def mark_server_available(self, server: str) -> None:
        """Server 恢复（如刷新成功）：它的全部 action 恢复可用。"""
        if server not in self._server_status:
            raise KeyError(f"未登记的 Server: {server}")
        self._server_status[server] = (True, None)
        self._set_server_available(server, True, None)

    def _set_server_available(
        self, server: str, available: bool, reason: str | None
    ) -> None:
        for name, spec in self._actions.items():
            if spec.server == server:
                self._actions[name] = replace(
                    spec, available=available, unavailable_reason=reason
                )

    def servers(self) -> list[dict[str, Any]]:
        """每个来源 Server 的状态与工具数量（本地 action 不计入）。"""
        report = []
        for server, (available, reason) in self._server_status.items():
            specs = [spec for spec in self._actions.values() if spec.server == server]
            report.append(
                {
                    "server": server,
                    "status": "available" if available else "unavailable",
                    "reason": reason,
                    "tools": len(specs),
                    "available_tools": sum(1 for spec in specs if spec.available),
                }
            )
        return report

    def write_names(self) -> set[str]:
        """声明为写操作、且当前可用的 action 名称（远程写工具默认需要审批）。

        `read_only` 未声明的 action（本地函数都是如此）不计入。
        """
        return {
            name
            for name, spec in self._actions.items()
            if spec.read_only is False and spec.available
        }

    async def call(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Observation:
        """按名称调用真实函数，本地与远程走同一个入口。

        规则：
        - 名称不存在：立即抛 `KeyError`，不寻找相似工具；
        - 已登记但不可用：返回 `Observation(ok=False, tool_unavailable)`；
        - 参数缺失或多传：用函数签名 `bind` 做最基础检查，失败立即抛 `TypeError`；
        - 函数执行成功：结果封装成 `Observation(ok=True)`；
          函数直接返回 Observation（如远程调用桥）时原样透传；
        - 函数内部抛异常：返回 `Observation(ok=False, action_error)`，交给循环处理。

        manager 不总结结果，也不决定 ReAct 的下一步。
        """
        spec = self.get(name)  # 未知名称立即 KeyError

        if not spec.available:
            meta: dict[str, Any] = {
                "action": name,
                "layer": "availability",
                "retryable": False,
            }
            if spec.server is not None:
                meta.update(source=spec.source, server=spec.server)
            return Observation(
                action_id=f"call_{name}",
                ok=False,
                error=f"tool_unavailable: {spec.unavailable_reason}",
                meta=meta,
            )

        arguments = arguments or {}
        try:
            inspect.signature(spec.func).bind(**arguments)
        except TypeError as exc:
            raise TypeError(f"invalid_arguments for action {name}: {exc}") from exc

        try:
            if inspect.iscoroutinefunction(spec.func):
                result = await spec.func(**arguments)
            else:
                result = spec.func(**arguments)
        except Exception as exc:
            return Observation(
                action_id=f"call_{name}",
                ok=False,
                error=f"action_error: {type(exc).__name__}: {exc}",
                meta={"action": name},
            )

        if isinstance(result, Observation):
            return result
        return Observation(
            action_id=f"call_{name}",
            ok=True,
            data=result,
            meta={"action": name},
        )
