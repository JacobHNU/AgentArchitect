"""把 pydantic 模型编译成 Agently output spec。"""

from __future__ import annotations

import types
from enum import Enum
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel


def _unwrap(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def to_spec(model: type[BaseModel]) -> dict[str, tuple[Any, str, bool]]:
    spec: dict[str, tuple[Any, str, bool]] = {}
    for name, field in model.model_fields.items():
        annotation = _unwrap(field.annotation)
        if get_origin(annotation) is list:
            inner = _unwrap(get_args(annotation)[0])
            annotation = [inner]
        spec[name] = (annotation, field.description or "", field.is_required())
    return spec
