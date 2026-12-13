"""步骤 5：先定行动拆解——notebook 12 §2.3 的关键决策。

拆不拆，不取决于文档长短，而取决于"一次请求还能不能把每一部分写深"。
拆分依据是**决策依赖**（不是目录顺序）：

| 任务 | 覆盖部分 | 依赖 | 输出 |
| --- | --- | --- | --- |
| T1 背景与用户 | background、users | 无 | 业务问题、目标、角色、需求 |
| T2 价值与场景 | value、scenarios | T1 的角色与需求 | 价值维度、衡量指标、关键场景 |
| T3 功能与交互 | features、interaction | T2 的场景 | 功能清单、MVP 边界、主流程 |
| T4 实现与风险 | implementation、risks | T1–T3 | 分层方案、风险清单、验证计划 |

拆解由程序在执行前固化，不进 ReAct Loop：ReAct 适合"路径不确定、
边做边看"；本场景是"目标明确、但单次输出不够深"，拆解结果要稳定、
可校验、可重试。
"""

from __future__ import annotations

from .contracts import SECTION_KEYS, ActionItem, SectionKey

# 四条拆分原则（§2.3）：一个任务只回答一类问题；依赖显式化；
# 每个任务有自己的验收；任务数量可控（四个是本案例的粒度）。
_DEFAULT_ITEMS: tuple[ActionItem, ...] = (
    ActionItem(
        id="T1",
        goal="明确业务问题、目标与目标用户：谁在链路的什么位置、各自需要什么",
        sections=["background", "users"],
        depends_on=[],
        input_spec=["需求描述全文"],
        output_spec={
            "background": "业务问题、目标结果，写清'为什么是现在做'；引用输入中的事实，不引入未确认的假设",
            "users": "三类角色在同一条链路中的位置、各自最关心什么、成功标准；角色必须具体",
        },
        acceptance=[
            "背景部分给出业务问题与目标结果，并与输入一致",
            "用户部分至少包含具体角色及其需求，不写'广大用户'这类泛化表述",
        ],
    ),
    ActionItem(
        id="T2",
        goal="基于 T1 的角色与需求，推导商业价值与关键场景",
        sections=["value", "scenarios"],
        depends_on=["T1"],
        input_spec=["需求描述全文", "T1 产出的角色与需求摘要"],
        output_spec={
            "value": "价值维度表：现状 → 产品之后 → 可衡量指标；指标必须可度量",
            "scenarios": "关键场景：触发时机、参与者、产品行为、成功标准；场景要落到 T1 的具体角色",
        },
        acceptance=[
            "价值部分每条价值都带可衡量指标",
            "场景部分至少一个场景能对应 T1 中的具体角色",
        ],
    ),
    ActionItem(
        id="T3",
        goal="基于 T2 的场景设计功能与交互：做什么、不做什么、用户怎样完成闭环",
        sections=["features", "interaction"],
        depends_on=["T2"],
        input_spec=["需求描述全文", "T2 产出的价值与场景摘要"],
        output_spec={
            "features": "按闭环组织的功能清单：模块、功能、输入、输出、优先级；必须写清 MVP 边界（明确不做的事）",
            "interaction": "主流程 + 每阶段的用户动作、产品反馈、失败处理；体现低打扰、可修改、不猜、可追溯",
        },
        acceptance=[
            "功能部分有明确的 MVP 边界（'不做'清单）",
            "每个功能都能在 T2 的场景中找到落点",
        ],
    ),
    ActionItem(
        id="T4",
        goal="给出实现分层与风险验证：怎么落地、什么会失败、怎样验证",
        sections=["implementation", "risks"],
        depends_on=["T1", "T2", "T3"],
        input_spec=["需求描述全文", "T1–T3 的关键结论摘要"],
        output_spec={
            "implementation": "分层表：每层职责与关键设计；只定'怎么分层、各层负责什么'，不锁定具体供应商；给出核心数据对象的字段契约",
            "risks": "风险清单：风险、影响、缓解、验证方式；给出分阶段的验证路径",
        },
        acceptance=[
            "实现部分有分层与核心数据契约",
            "风险部分每条都带缓解与验证方式，覆盖 T3 中的外部依赖",
        ],
    ),
)


def default_decomposition() -> list[ActionItem]:
    """返回 T1–T4 的全新副本（调用方可自由改写状态而不影响默认拆解）。"""
    return [item.model_copy(deep=True) for item in _DEFAULT_ITEMS]


def topological_order(items: list[ActionItem]) -> list[ActionItem]:
    """按依赖关系排出稳定执行顺序；成环或引用不存在的依赖直接报错。

    稳定性：同级行动项保持传入顺序——同一份拆解永远得到同一个顺序，
    这是"拆解结果可校验、可重试"的前提。
    """
    known = {item.id for item in items}
    for item in items:
        for dep in item.depends_on:
            if dep not in known:
                raise ValueError(f"行动项 {item.id} 依赖了不存在的任务: {dep!r}")

    order: list[ActionItem] = []
    done: set[str] = set()
    remaining = list(items)
    while remaining:
        ready = [it for it in remaining if all(d in done for d in it.depends_on)]
        if not ready:
            stuck = ", ".join(it.id for it in remaining)
            raise ValueError(f"行动项依赖成环，无法继续: {stuck}")
        for item in ready:
            order.append(item)
            done.add(item.id)
        remaining = [it for it in remaining if it.id not in done]
    return order


def item_for_section(items: list[ActionItem], key: SectionKey) -> ActionItem:
    """定位覆盖某个部分的行动项——§2.7 局部重跑的入口。"""
    for item in items:
        if key in item.sections:
            return item
    raise KeyError(f"没有行动项覆盖部分: {key!r}（合法 key: {SECTION_KEYS}）")
