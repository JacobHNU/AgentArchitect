"""模型请求层：Agently 的两种请求（§1.3 一次生成基线 + §2.5 行动项请求）。

复用课程同一套接入（`research_agent.llm.configure_agently()` + `.env`），
沿用仓库两层校验模式（`shared/llm.py`）：

- Agently output spec 让模型有明确的字段模板，并在预算内重试；
- pydantic 在应用侧做硬校验——校验失败的信息回填给 Agently 的
  validate_handler 触发请求级重试，重试耗尽抛 ``ModelOutputError``
  交给行动项循环（§2.5 失败隔离）。

``SectionGenerator(requester=...)`` 可注入伪请求函数，离线测试不碰网络。
"""

from __future__ import annotations

from typing import Any, Callable

from agently import Agently
from pydantic import ValidationError

from src.code.research_agent.llm import (
    LLM_AVAILABLE,
    LLM_CONFIG_HINT,
    configure_agently,
)

from .contracts import (
    SECTION_KEYS,
    SECTION_TITLES,
    ActionItem,
    ItemOutput,
    PlanDocument,
    ProductPlan,
    SectionDraft,
)


class ModelRequestError(RuntimeError):
    """调用级失败：网络、鉴权、超时——值得换一次尝试。"""


class ModelOutputError(ValueError):
    """输出级失败：模型返回缺字段、短正文、错 key——重试或标记 blocked。"""


# spec 的 key 顺序即模型看到的字段模板；SectionDraft 作为列表内元素类型
SECTION_DRAFT_SPEC: dict[str, tuple[Any, str, bool]] = {
    "key": (
        str,
        "部分标识，只能是 background/users/value/scenarios/features/"
        "interaction/implementation/risks 之一",
        True,
    ),
    "summary": (str, "一句话概要，不超过 80 字", False),
    "content": (str, "该部分正文，150–400 字，给具体判断", True),
}

PLAN_SPEC: dict[str, tuple[Any, str, bool]] = {
    "title": (str, "产品计划标题", True),
    "sections": ([SectionDraft], "恰好 8 个部分，按固定顺序", True),
}

ONCE_SYSTEM = "你是产品方案助手，只输出结构化结果。"
ITEM_SYSTEM = "你是产品计划的一个局部任务执行者，只输出被分配的部分。"
PLAN_SYSTEM = "你是产品讨论的推进者，只输出结构化的讨论计划。"

PLAN_INSTRUCT = """你是产品讨论的推进者。先不要写产品方案，只输出一份讨论计划。
要求：
1. 根据 routing 结果决定覆盖部分与顺序：sections 从 8 个部分（background产品背景/users目标用户/value商业价值/scenarios关键场景/features功能方案/interaction交互方案/implementation实现方案/risks风险与验证）中选择，order 是 sections 的一个置换（同一集合，可不同顺序）；routing 为 full 时覆盖全部 8 个部分；
2. 列出需要用户先确认的问题，最多 2 个；没有就给空数组；
3. 说明最终交付形式（deliverable）与验收标准（acceptance 至少一条，每条一句话）；
4. goal 一句话；不越界：只描述怎么推进，不提前写任何方案内容；
5. mode 必须与 routing 结果的 mode 一致；
6. 只输出 JSON 对象，字段为 goal / mode / sections / order / questions / deliverable / acceptance。"""

ONCE_INSTRUCT = """你是资深产品经理。基于用户给出的业务背景，输出一份完整产品计划。
要求：
1. 必须覆盖 8 个部分，key 依次为 background(产品背景)、users(目标用户)、value(商业价值)、scenarios(关键场景)、features(功能方案)、interaction(交互方案)、implementation(实现方案)、risks(风险与验证)，顺序固定不可增删；
2. 每个部分正文 150–400 字，给出具体判断，不要只写原则；
3. 每个部分另附一句概要 summary（不超过 80 字）；
4. 数字、角色、流程必须来自输入或可推导，不要编造；
5. 功能方案必须写清“不做什么”的 MVP 边界；
6. 只输出 JSON 对象，字段为 title 与 sections。"""

# 工程裁决的三个长度口径（§2.0）：上游只带摘要、每任务独立输入、输出上限由字段约束兜底
MAX_UPSTREAM_SUMMARY = 200


def build_item_payload(
    item: ActionItem,
    case_text: str,
    upstream: dict[str, str],
    emphasis: str | None = None,
) -> str:
    """组装一个行动项的请求上下文：需求 + 上游摘要 + 目标 + 产出要求 + 验收。

    ``emphasis``：Routing 侧重说明（§3.1——注意力和篇幅放在哪里），
    由 ``routing.emphasis_block`` 生成；None 表示本次没有路由决策。
    """
    lines = ["【需求描述】", case_text, "", "【上游摘要】（已完成部分的一句话结论，只带必要摘要、不传全文）"]
    if upstream:
        for key, summary in upstream.items():
            lines.append(f"- {SECTION_TITLES.get(key, key)}（{key}）：{summary}")
    else:
        lines.append("（无）")
    lines += ["", "【本任务目标】", item.goal]
    lines += ["", "【可用材料】"] + [f"- {m}" for m in item.input_spec]
    lines += ["", "【覆盖部分与产出要求】"]
    for key in item.sections:
        lines.append(f"- key={key}（{SECTION_TITLES[key]}）：{item.output_spec.get(key, '')}")
    lines += ["", "【验收标准】"] + [f"- {a}" for a in item.acceptance]
    if emphasis:
        lines += ["", "【本次侧重】", emphasis]
    return "\n".join(lines)


def build_item_instruct(item: ActionItem) -> str:
    keys = "、".join(item.sections)
    return f"""你负责产品计划中的一个局部任务（{item.id}），只产出分配给你的部分，不要写其他部分。
要求：
1. sections 数组必须覆盖：{keys}，key 与顺序完全一致，不能多、不能少、不能重复；
2. 每个部分正文 150–400 字，给具体判断和结构化要点，不写原则套话；
3. 每部分附一句概要 summary（不超过 80 字）；
4. 上游摘要给出的结论直接使用，不要重新推断，也不要复述上游全文；
5. 数字、角色、流程来自需求描述或上游摘要，不要编造；
6. 只输出 JSON 对象：{{"sections": [{{"key", "summary", "content"}}]}}。"""


def _normalize_plan(data: dict[str, Any]) -> dict[str, Any]:
    """工程侧收敛计划草稿：补缺 title、按固定顺序重排。

    key 集合与 8 个部分不一致时原样返回——交给校验失败与重试，
    不替模型编造缺失的部分。
    """
    sections = data.get("sections")
    if not isinstance(sections, list):
        return data
    fixed: list[dict[str, Any]] = []
    for raw in sections:
        if not isinstance(raw, dict):
            return data
        section = dict(raw)
        key = str(section.get("key") or "").strip()
        section["key"] = key
        if not str(section.get("title") or "").strip():
            section["title"] = SECTION_TITLES.get(key, "")
        fixed.append(section)
    keys = [s["key"] for s in fixed]
    if sorted(keys) != sorted(SECTION_KEYS):
        return data
    fixed.sort(key=lambda s: SECTION_KEYS.index(s["key"]))
    return {**data, "sections": fixed}


def _plan_guard(data: Any, context: Any = None) -> dict[str, Any]:
    try:
        ProductPlan.model_validate(_normalize_plan(data))
    except ValidationError as exc:
        return {"ok": False, "reason": str(exc)[:400]}
    return {"ok": True}


def _item_guard(item: ActionItem):
    def guard(data: Any, context: Any = None) -> dict[str, Any]:
        try:
            ItemOutput.model_validate(data).collect(item)
        except (ValidationError, ValueError) as exc:
            return {"ok": False, "reason": str(exc)[:400]}
        return {"ok": True}

    return guard


_agently_ready = False


def _ensure_agently() -> None:
    global _agently_ready
    if not _agently_ready:
        if not LLM_AVAILABLE:
            raise RuntimeError(LLM_CONFIG_HINT)
        configure_agently()
        _agently_ready = True


class SectionGenerator:
    """两种请求的统一入口：``request_plan``（一次生成）与 ``request_sections``（行动项）。

    ``requester(payload, instruct) -> dict`` 可注入伪请求函数用于离线测试；
    真实路径经 Agently ``validate_handler`` 在预算内重试，仍失败则抛
    ``ModelOutputError``。
    """

    def __init__(
        self,
        requester: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> None:
        self._requester = requester
        self.calls: list[dict[str, str]] = []  # 请求记录：kind/payload/instruct

    def _send(
        self,
        *,
        kind: str,
        payload: str,
        instruct: str,
        system: str,
        spec: dict[str, tuple[Any, str, bool]],
        ensure: list[str],
        guard: Callable[..., dict[str, Any]],
    ) -> dict[str, Any]:
        self.calls.append({"kind": kind, "payload": payload, "instruct": instruct})
        if self._requester is not None:
            data = self._requester(payload, instruct)
            if not isinstance(data, dict):
                raise ModelOutputError(f"注入的 requester 返回了 {type(data).__name__}，期望 dict")
            return data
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
            raise ModelRequestError(f"{type(exc).__name__}: {str(exc)[:300]}") from exc
        if not isinstance(data, dict):
            raise ModelOutputError(f"模型返回不是 JSON 对象: {type(data).__name__}")
        return data

    def request_plan(self, case_text: str, title: str) -> ProductPlan:
        """§1.3 基线：一次请求生成完整产品计划。"""
        instruct = f"{ONCE_INSTRUCT}\n产品计划标题固定为：{title}"
        data = self._send(
            kind="plan",
            payload=case_text,
            instruct=instruct,
            system=ONCE_SYSTEM,
            spec=PLAN_SPEC,
            ensure=["title", "sections"],
            guard=_plan_guard,
        )
        try:
            return ProductPlan.model_validate(_normalize_plan(data))
        except ValidationError as exc:
            raise ModelOutputError(f"一次生成的计划未通过契约校验: {str(exc)[:400]}") from exc

    def request_plan_document(self, payload: str) -> PlanDocument:
        """§4.3：一次结构化请求生成 Plan 文书（先停在计划，不写方案）。

        spec 引导字段形状，pydantic 在应用侧硬校验三道工程边界：
        sections 子集去重、order 是置换、questions ≤ 2；非法输出经
        Agently validate_handler 重试一轮后仍失败抛 ``ModelOutputError``。
        """
        plan_spec: dict[str, tuple[Any, str, bool]] = {
            "goal": (str, "本次讨论要达成什么，一句话", True),
            "mode": (str, "与路由结果一致的讨论模式", True),
            "sections": ([str], "覆盖的部分 key 列表（8 个 key 的子集，无重复）", True),
            "order": ([str], "推进顺序，与 sections 相同集合的一个排列", True),
            "questions": ([str], "需要用户先确认的问题，最多 2 个", False),
            "deliverable": (str, "最终交付形式，一句话", True),
            "acceptance": ([str], "验收标准，至少一条", True),
        }

        def guard(data: Any, context: Any = None) -> dict[str, Any]:
            try:
                PlanDocument.model_validate(data)
            except ValidationError as exc:
                return {"ok": False, "reason": str(exc)[:400]}
            return {"ok": True}

        data = self._send(
            kind="plan_doc",
            payload=payload,
            instruct=PLAN_INSTRUCT,
            system=PLAN_SYSTEM,
            spec=plan_spec,
            ensure=["goal", "mode", "sections", "order", "deliverable", "acceptance"],
            guard=guard,
        )
        try:
            return PlanDocument.model_validate(data)
        except ValidationError as exc:
            raise ModelOutputError(f"Plan 文书未通过契约校验: {str(exc)[:400]}") from exc

    def request_sections(
        self,
        item: ActionItem,
        case_text: str,
        upstream: dict[str, str],
        emphasis: str | None = None,
    ) -> dict[str, SectionDraft]:
        """§2.5：一个行动项的局部生成请求。上游只传摘要（工程裁剪，不传全文）。

        ``emphasis``：Routing 侧重说明，进入 payload 的【本次侧重】块。
        """
        payload = build_item_payload(item, case_text, upstream, emphasis=emphasis)
        data = self._send(
            kind="item",
            payload=payload,
            instruct=build_item_instruct(item),
            system=ITEM_SYSTEM,
            spec={"sections": ([SectionDraft], "本任务覆盖的部分，个数与 key 见任务说明", True)},
            ensure=["sections"],
            guard=_item_guard(item),
        )
        try:
            output = ItemOutput.model_validate(data)
            return output.collect(item)
        except (ValidationError, ValueError) as exc:
            raise ModelOutputError(f"任务 {item.id} 的输出未通过契约校验: {str(exc)[:400]}") from exc
