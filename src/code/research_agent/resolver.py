"""E7：ToolResolver 与 ToolPalette。

解决“工具很多时，模型怎么知道该看哪几个”：

1. 权限过滤必须在召回之前，未授权工具不进入候选集；
2. 用名称、描述、tags 做轻量召回；
3. 只把选中的 spec 放进 prompt（palette），而不是全量 schema。
"""

from __future__ import annotations

from dataclasses import dataclass

from .tools import ToolSpec


@dataclass(frozen=True)
class ToolPalette:
    """本轮挂载给模型的工具集合。"""

    specs: tuple[ToolSpec, ...]
    query: str

    @property
    def names(self) -> list[str]:
        return [spec.name for spec in self.specs]

    def prompt_payload(self) -> list[dict]:
        # tags 只参与召回，不进入模型上下文
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
            }
            for spec in self.specs
        ]

    def __len__(self) -> int:
        return len(self.specs)


class ToolResolver:
    def __init__(self, specs: list[ToolSpec], allowed: set[str] | None = None):
        self.specs = list(specs)
        self.allowed = allowed

    def visible_specs(self) -> list[ToolSpec]:
        """权限过滤：发生在召回和排序之前。"""
        if self.allowed is None:
            return list(self.specs)
        return [spec for spec in self.specs if spec.name in self.allowed]

    @staticmethod
    def _tokens(query: str) -> list[str]:
        return [token for token in query.lower().split() if token]

    @staticmethod
    def _score(spec: ToolSpec, tokens: list[str]) -> int:
        haystack = " ".join([spec.name, spec.description, *spec.tags]).lower()
        return sum(1 for token in tokens if token in haystack)

    def resolve(self, query: str, top_k: int = 4) -> ToolPalette:
        candidates = self.visible_specs()
        tokens = self._tokens(query)
        ranked = sorted(
            ((self._score(spec, tokens), spec) for spec in candidates),
            key=lambda item: (-item[0], item[1].name),
        )
        if top_k <= 0:
            return ToolPalette(tuple(), query)
        return ToolPalette(tuple(spec for _, spec in ranked[:top_k]), query)
