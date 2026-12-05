"""单组抽取。

目的：一次只让模型负责一个字段组，结构校验失败时由 Agently 在预算内重试。
功能：
- to_spec：把 pydantic 模型编译成 Agently output spec
- extract_group：生成、结构校验、返回原始文本与错误
使用方式：
    from src.code.shared.llm import extract_group

    record = extract_group("salary", salary_text)
    if record["ok"]:
        salary = record["data"]
"""

import time
import types
from typing import Any, Union, get_args, get_origin

from agently import Agently
from pydantic import BaseModel, ValidationError

from . import config  # noqa: F401  （导入即初始化 Agently 设置）
from .contract import BasicFields, RequirementsFields, SalaryFields
from .prompts import GROUP_PROMPTS, SYSTEM_ROLE

GROUP_MODELS: dict[str, type[BaseModel]] = {
    "basic": BasicFields,
    "salary": SalaryFields,
    "requirements": RequirementsFields,
}


def _unwrap_optional(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def to_spec(model: type[BaseModel]) -> dict[str, tuple[Any, str, bool]]:
    """把 pydantic 模型转成 Agently 的 output spec。"""
    spec: dict[str, tuple[Any, str, bool]] = {}
    for name, field in model.model_fields.items():
        annotation = _unwrap_optional(field.annotation)
        if get_origin(annotation) is list:
            inner = _unwrap_optional(get_args(annotation)[0])
            annotation = [inner]
        spec[name] = (annotation, field.description or "", field.is_required())
    return spec


GROUP_SPECS = {name: to_spec(model) for name, model in GROUP_MODELS.items()}


def extract_group(group: str, text: str, max_retries: int = 1) -> dict[str, Any]:
    """抽取一个字段组。

    返回：{"ok", "data", "text", "error", "ms"}
    ok=False 时 data 为 None，由编排层决定是否重试。
    """
    if group not in GROUP_MODELS:
        raise ValueError(f"未知字段组: {group!r}")

    model = GROUP_MODELS[group]
    spec = GROUP_SPECS[group]
    state: dict[str, str | None] = {"error": None}

    def guard(data: Any, context: Any = None) -> dict[str, Any]:
        try:
            model.model_validate(data)
        except ValidationError as exc:
            state["error"] = str(exc)[:400]
            return {"ok": False, "reason": state["error"]}
        return {"ok": True}

    agent = (
        Agently.create_agent()
        .system(SYSTEM_ROLE)
        .input(text)
        .instruct(GROUP_PROMPTS[group])
        .output(spec, format="json")
    )

    started = time.perf_counter()
    try:
        data = agent.start(
            ensure_keys=list(spec),
            validate_handler=guard,
            max_retries=max_retries,
            raise_ensure_failure=False,
        )
    except Exception as exc:  # 网络、鉴权、超时等调用级失败
        return {
            "ok": False,
            "data": None,
            "text": "",
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "ms": int((time.perf_counter() - started) * 1000),
        }

    try:
        raw_text = agent.get_text()
    except Exception:
        raw_text = ""

    ok = isinstance(data, dict)
    if ok:
        try:
            model.model_validate(data)
        except ValidationError as exc:
            ok = False
            state["error"] = str(exc)[:400]

    return {
        "ok": ok,
        "data": data if ok else None,
        "text": raw_text,
        "error": None if ok else (state["error"] or "模型返回不是对象"),
        "ms": int((time.perf_counter() - started) * 1000),
    }
