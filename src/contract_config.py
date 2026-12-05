"""业务契约配置加载器。

目的：把稳定内容（角色、缺失值策略、步骤、规则、输出契约）从代码移到 YAML，
由业务同学独立维护；代码只负责加载、编译和校验。

功能：
- load(path) / discover()：读取配置并校验必需段落
- role / missing / steps / rules / rules_text：稳定内容的读取接口
- output_spec：编译成 Agently 可用的 output spec
- assert_matches(model)：与 pydantic 守卫做字段名、必填、枚举、嵌套结构的漂移检查

使用方式：
    from contract_config import ContractConfig

    cfg = ContractConfig.load("config/job_posting.yaml")
    cfg.assert_matches(JobPosting)

    agent = (
        Agently.create_agent()
        .system(cfg.role)
        .input(source_text)
        .instruct(cfg.rules_text)
        .output(cfg.output_spec, format="json")
    )
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, get_args

import yaml
from pydantic import BaseModel, ConfigDict, create_model


def _make_enum(name: str, values: list[Any]) -> type[Enum]:
    return Enum(name, {f"v{index}": value for index, value in enumerate(values)})


def _to_type(field: dict[str, Any]) -> Any:
    kind = field["type"]
    if kind == "string":
        return str
    if kind == "number":
        return float
    if kind == "integer":
        return int
    if kind == "boolean":
        return bool
    if kind == "array":
        return [_to_type(field["items"])]
    if kind == "enum":
        return _make_enum(f"{field['name']}_enum", field["values"])
    if kind == "object":
        return create_model(
            f"{field['name']}_model",
            __module__=__name__,
            __config__=ConfigDict(extra="forbid"),
            **{
                child["name"]: (
                    _to_type(child),
                    ... if child.get("required", True) else None,
                )
                for child in field["fields"]
            },
        )
    raise ValueError(f"未知字段类型: {kind!r}（字段 {field.get('name')}）")


def _to_spec(fields: list[dict[str, Any]]) -> dict[str, tuple[Any, str, bool]]:
    return {
        field["name"]: (
            _to_type(field),
            field.get("description", ""),
            bool(field.get("required", True)),
        )
        for field in fields
    }


def _as_model(annotation: Any) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for arg in get_args(annotation):
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    return None


def _as_enum(annotation: Any) -> type[Enum] | None:
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return annotation
    for arg in get_args(annotation):
        if isinstance(arg, type) and issubclass(arg, Enum):
            return arg
    return None


@dataclass
class ContractConfig:
    """一份业务契约配置的加载结果。"""

    path: Path
    raw: dict[str, Any]
    output_spec: dict[str, tuple[Any, str, bool]]

    @classmethod
    def load(cls, path: str | Path) -> "ContractConfig":
        config_path = Path(path)
        if not config_path.exists():
            raise FileNotFoundError(f"找不到配置文件: {config_path}")

        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"配置文件顶层必须是对象: {config_path}")

        required_sections = {"role", "missing_strategy", "steps", "rules", "output"}
        missing = required_sections - set(raw)
        if missing:
            raise ValueError(f"配置缺少段落: {', '.join(sorted(missing))}")

        if not isinstance(raw["output"], list) or not raw["output"]:
            raise ValueError("配置 output 必须是非空列表")

        return cls(path=config_path, raw=raw, output_spec=_to_spec(raw["output"]))

    @classmethod
    def discover(cls, relative: str = "config/job_posting.yaml") -> "ContractConfig":
        for base in (Path.cwd(), *Path.cwd().parents):
            candidate = base / relative
            if candidate.exists():
                return cls.load(candidate)
        raise FileNotFoundError(f"从 {Path.cwd()} 向上未找到 {relative}")

    @property
    def version(self) -> str:
        return str(self.raw.get("version", "unversioned"))

    @property
    def role(self) -> str:
        return str(self.raw["role"]).strip()

    @property
    def missing(self) -> dict[str, Any]:
        return dict(self.raw["missing_strategy"])

    @property
    def steps(self) -> list[str]:
        return list(self.raw["steps"])

    @property
    def rules(self) -> list[dict[str, str]]:
        return list(self.raw["rules"])

    @property
    def rules_text(self) -> str:
        return "\n".join(
            [
                "缺失值策略：",
                f"- {self.missing.get('rule', '')}",
                "",
                "处理步骤：",
                *[f"{index}. {text}" for index, text in enumerate(self.steps, 1)],
                "",
                "业务规则：",
                *[f"{rule['id']}. {rule['text']}" for rule in self.rules],
            ]
        )

    def assert_matches(self, model: type[BaseModel]) -> None:
        """检查 YAML 契约与 pydantic 守卫是否描述同一份结构。"""
        errors: list[str] = []
        self._collect_mismatches(self.raw["output"], model, "", errors)
        if errors:
            raise ValueError("配置与模型不一致：\n- " + "\n- ".join(errors))

    def _collect_mismatches(
        self,
        fields: list[dict[str, Any]],
        model: type[BaseModel],
        prefix: str,
        errors: list[str],
    ) -> None:
        config_names = {field["name"] for field in fields}
        model_names = set(model.model_fields)

        for name in sorted(config_names - model_names):
            errors.append(f"{prefix}{name}: 配置有、模型没有")
        for name in sorted(model_names - config_names):
            errors.append(f"{prefix}{name}: 模型有、配置没有")

        for field in fields:
            name = field["name"]
            if name not in model.model_fields:
                continue
            guard = model.model_fields[name]
            field_path = f"{prefix}{name}"

            if bool(field.get("required", True)) != guard.is_required():
                errors.append(f"{field_path}: 必填标记不一致")

            if field["type"] == "enum":
                guard_enum = _as_enum(guard.annotation)
                if guard_enum is None:
                    errors.append(f"{field_path}: 配置声明为枚举，模型不是枚举")
                else:
                    expected = {str(value) for value in field["values"]}
                    actual = {str(member.value) for member in guard_enum}
                    if expected != actual:
                        errors.append(f"{field_path}: 枚举值差异 {expected ^ actual}")

            if field["type"] == "object":
                nested_model = _as_model(guard.annotation)
                if nested_model is None:
                    errors.append(f"{field_path}: 配置声明为对象，模型不是嵌套模型")
                else:
                    self._collect_mismatches(field["fields"], nested_model, f"{field_path}.", errors)
