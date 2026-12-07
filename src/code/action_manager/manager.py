"""07：最小 Action Manager。

把普通 Python 函数纳入统一目录：

- 注册：`register(name, description, func)` 或 `@manager.register(...)`
- 读取：`get(name)` / `get_many(names)` / `describe(names)`
- 调用：`await manager.call(name, arguments) -> Observation`

最小数据模型只有四项：name、description、args_model、func。
权限、版本、副作用等治理字段留到后续课程扩展。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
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
    """一项 action 的最小描述。"""

    name: str
    description: str
    args_model: type[BaseModel]
    func: ActionFunc

    @property
    def parameters(self) -> dict[str, Any]:
        return self.args_model.model_json_schema()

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

    def register(
        self,
        func: ActionFunc | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        args: type[BaseModel] | None = None,
    ):
        """注册一项 action。

        用法一：`manager.register(search)`
        用法二：`manager.register(search, name="web_search", description="...")`
        用法三：`@manager.register`
        用法四：`@manager.register(name="web_search", description="...")`

        归一规则：
        - 没传 name：使用函数名；
        - 没传 description：使用函数 docstring；
        - 没传 args：从函数签名推导；
        - args 中的字段必须与函数参数一一对应。
        """
        if func is None:

            def decorator(target: ActionFunc) -> ActionFunc:
                self.register(
                    target,
                    name=name,
                    description=description,
                    args=args,
                )
                return target

            return decorator

        if not callable(func):
            raise TypeError("func 必须可调用")

        resolved_name = (name or func.__name__).strip()
        if not resolved_name:
            raise ValueError("action name 不能为空")
        if resolved_name in self._actions:
            raise ValueError(f"action 已存在: {resolved_name}")

        resolved_description = (description or inspect.getdoc(func) or "").strip()
        if not resolved_description:
            raise ValueError(
                f"action {resolved_name} 缺少 description，且函数没有 docstring"
            )

        resolved_args = args or build_args_model(func)
        self._validate_args_match(func, resolved_args)

        self._actions[resolved_name] = ActionSpec(
            name=resolved_name,
            description=resolved_description,
            args_model=resolved_args,
            func=func,
        )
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

    def names(self) -> list[str]:
        return list(self._actions)

    def __len__(self) -> int:
        return len(self._actions)

    async def call(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Observation:
        """按名称调用真实函数。

        规则：
        - 名称不存在：立即抛 `KeyError`，不寻找相似工具；
        - 参数缺失或多传：用函数签名 `bind` 做最基础检查，失败立即抛 `TypeError`；
        - 函数执行成功：结果封装成 06 课的 `Observation(ok=True)`；
        - 函数内部抛异常：返回 `Observation(ok=False, action_error)`，交给 06 的循环处理。

        manager 不总结结果，也不决定 ReAct 的下一步。
        """
        spec = self.get(name)  # 未知名称立即 KeyError

        arguments = arguments or {}
        try:
            inspect.signature(spec.func).bind(**arguments)
        except TypeError as exc:
            raise TypeError(f"invalid_arguments for action {name}: {exc}") from exc

        try:
            if inspect.iscoroutinefunction(spec.func):
                data = await spec.func(**arguments)
            else:
                data = spec.func(**arguments)
        except Exception as exc:
            return Observation(
                action_id=f"call_{name}",
                ok=False,
                error=f"action_error: {type(exc).__name__}: {exc}",
                meta={"action": name},
            )

        return Observation(
            action_id=f"call_{name}",
            ok=True,
            data=data,
            meta={"action": name},
        )
