"""模型请求层：Agently 的结构化请求通道（与 12 课同款双层校验）。

- Agently output spec 给模型字段模板，JSON 解析失败/缺 key 时请求级重试；
- pydantic 在应用侧硬校验，校验失败经 ``validate_handler`` 触发 Agently
  重试一轮，仍失败抛 ``RequestError`` 交给调用方（轮次/Loop 自行兜底）；
- ``requester(payload, instruct) -> dict`` 可注入伪请求函数，离线测试不碰网络。

配置复用课程同一套接入（``research_agent.llm.configure_agently()`` + `.env`）。
"""

from __future__ import annotations

from typing import Any, Callable

from agently import Agently
from pydantic import BaseModel, ValidationError

from src.code.research_agent.llm import (
    LLM_AVAILABLE,
    LLM_CONFIG_HINT,
    configure_agently,
)


class RequestError(RuntimeError):
    """调用级失败：网络、鉴权、超时。"""

    @property
    def retryable(self) -> bool:
        message = str(self).lower()
        return any(word in message for word in (
            "timeout", "timed out", "connection", "rate limit", "429", "502", "503", "504",
            "超时", "连接中断", "限流",
        ))


class OutputError(ValueError):
    """输出级失败：模型返回未通过契约校验。"""


_agently_ready = False


def _ensure_agently() -> None:
    global _agently_ready
    if not _agently_ready:
        if not LLM_AVAILABLE:
            raise RuntimeError(LLM_CONFIG_HINT)
        configure_agently()
        _agently_ready = True


def _default_requester(payload: str, instruct: str, *, system: str, spec: dict,
                       ensure: list[str], guard) -> dict[str, Any]:
    _ensure_agently()
    agent = (
        Agently.create_agent()
        .system(system)
        .input(payload)
        .instruct(instruct)
        .output(spec, format="json")
    )
    try:
        data = agent.start(
            ensure_keys=ensure,
            validate_handler=guard,
            max_retries=1,
            raise_ensure_failure=False,
        )
    except Exception as exc:
        raise RequestError(f"{type(exc).__name__}: {str(exc)[:300]}") from exc
    if not isinstance(data, dict):
        raise OutputError(f"模型返回不是 JSON 对象: {type(data).__name__}")
    return data


class JsonRequester:
    """结构化请求入口：注入 ``requester`` 即可离线测试。

    真实路径：Agently 请求 + pydantic 守卫（校验规则在 instruct 里先讲清，
    不让重试变成盲规则发现）。
    ``progress``：流式进度回调——每次请求前后实时通知（demo 传 print+flush，
    测试不传保持安静）。
    """

    def __init__(
        self,
        requester: Callable[..., dict[str, Any]] | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self._custom = requester
        self.progress = progress
        self.calls: list[dict[str, str]] = []

    def request(
        self,
        *,
        payload: str,
        instruct: str,
        system: str,
        spec: dict[str, tuple[Any, str, bool]],
        ensure: list[str],
        out_model: type[BaseModel],
    ) -> BaseModel:
        self.calls.append({"payload": payload, "instruct": instruct})
        if self.progress:
            self.progress("⏳ 请求模型中（约 20–90 秒）…")

        def guard(data: Any, context: Any = None) -> dict[str, Any]:
            try:
                out_model.model_validate(data)
            except ValidationError as exc:
                return {"ok": False, "reason": str(exc)[:400]}
            return {"ok": True}

        if self._custom is not None:
            data = self._custom(payload, instruct)
            if not isinstance(data, dict):
                raise OutputError(f"注入的 requester 返回了 {type(data).__name__}，期望 dict")
        else:
            data = _default_requester(
                payload, instruct, system=system, spec=spec, ensure=ensure, guard=guard
            )
        try:
            model = out_model.model_validate(data)
        except ValidationError as exc:
            if self.progress:
                self.progress("✗ 返回未通过契约校验")
            raise OutputError(f"输出未通过契约校验: {str(exc)[:400]}") from exc
        if self.progress:
            self.progress("✓ 模型已返回并通过校验")
        return model
