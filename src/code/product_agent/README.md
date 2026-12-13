# product_agent：从用户需求到产品设计文档（第 12 课 第 1–2 章）

对应 notebook《12 模型驱动的决策模式及复杂回路设计（上）》第 0–2 章：
以"AI 会议行动项跟进助手"为贯穿案例，走通 §2.0 的**九步执行链路**——
需求 → 模型请求 → 产品计划 → 有结构的产品计划 → 先定行动拆解 →
行动项 → 循环生成 → 组装 → 最终文档。

模型与工程的分工：模型只做"写某一部分"的局部生成（步骤 2/3/4/7）；
拆解表、依赖顺序、组装、验收全部由程序裁决（步骤 5/6/8/9）。

## 模块结构

| 文件 | 职责 | 课程位置 |
| --- | --- | --- |
| `contracts.py` | `RequirementBrief`（需求四块）、`ProductSection/ProductPlan`（8 部分契约）、`ActionItem`（七字段）、`ItemOutput/ItemState/PipelineRunResult` | §1.2、§2.1、§2.2、§2.4、§2.5 |
| `decompose.py` | T1–T4 默认拆解（按决策依赖）、`topological_order`、`item_for_section` | §2.3 步骤 5、§2.4 步骤 6 |
| `model.py` | `SectionGenerator`：一次生成 + 行动项两种请求；spec + pydantic 双层校验；`requester` 注入点 | §1.3、§2.5 |
| `generate.py` | `generate_once` 基线、`run_items` 计划驱动的循环 | §1.3、§2.5 步骤 7 |
| `assemble.py` | `assemble`（缺/短直接报错）、`to_markdown`、`consistency_issues` | §2.6 步骤 8、§2.7 步骤 9 |
| `pipeline.py` | `run_pipeline(decision=)` 九步编排（接 Routing）、`rerun_section`（自动沿用决策）局部重跑回流 | §2.0、§2.7、§3.3 |
| `routing.py` | `recognize_intent` 意图识别、`MODE_EMPHASIS` 侧重映射、`emphasis_block` 注入生成 | §3.1–§3.3 |
| `case.py` | 第 0 章案例的需求描述 | §2.1 步骤 1 |
| `demo.py` | 真实运行入口（`--mode split/once/compare`） | — |

## 快速开始

```bash
# 离线测试（伪生成器，不碰网络）
python -m pytest src/code/product_agent/tests -q

# 真实模型（.env：AGENT_PROVIDER 与对应 KEY/BASE_URL/MODEL）
python -m src.code.product_agent.demo                # 意图识别 + 九步拆解生成
python -m src.code.product_agent.demo --ask "能不能接飞书开放平台？"   # 换用户输入探测路由
python -m src.code.product_agent.demo --mode once    # 第 1 章基线（1 次请求，不路由）
python -m src.code.product_agent.demo --mode compare # 两者对比 + 逐部分字数表
```

意图识别（§3.2 三例已实测：business 0.96 / scenario 0.90 / technical 0.92，
模糊输入由模型按"信号不足选 full"直接判 full）：

```python
from src.code.product_agent.routing import recognize_intent, emphasis_for
from src.code.product_agent.pipeline import run_pipeline

decision = recognize_intent("我们已经有飞书，能不能直接接它的开放平台？",
                            case_text=brief.background, explicit_mode=None)
# RouteDecision(mode='technical', confidence=0.92, reason='…')

run = run_pipeline(brief, title=DEFAULT_TITLE, decision=decision)
# decision → MODE_EMPHASIS → emphasis_block → 每个行动项 payload 的【本次侧重】块
# 只影响篇幅与注意力（§3.1）；结构/顺序/验收不变（§3.4）
# 决策留痕 run.decision；rerun_section 默认沿用同一决策
```

文档写入 `outputs/product_agent/`（不入库）。实测对比（2026-12-12，mimo-v2.6-flash）：
一次生成 8 部分合计 2057 字（每部分 233–297 字），拆解生成合计 3628 字
（每部分 315–598 字）——同样 150–400 字的长度要求下，粒度决定深度。

## 设计要点

1. **步骤 5 不进 ReAct Loop（§2.3）**：ReAct 适合"路径不确定、边做边看"；
   本场景"目标明确、但单次输出不够深"，拆解在执行前由程序固化
   （`decompose._DEFAULT_ITEMS`），结果稳定、可校验、可重试。
2. **行动项七字段（§2.4）**：`id/goal/sections/depends_on/input_spec/
   output_spec/acceptance`——字段缺失的行动项一定在组装时暴露。
3. **三个长度问题（§2.0）**：上游只传概要（`summaries`，不传全文）；
   每任务独立 `input_spec`/`output_spec`；输出长短由 pydantic 字段约束兜底。
4. **失败隔离（§2.5）**：单任务应用级重试（默认 2 次）耗尽 → `blocked`；
   依赖它的行动项不再请求、直接 blocked；重跑只补缺的部分。
5. **组装是程序的事（§2.6）**：`assemble` 原样保留局部结果，缺部分/过短
   直接抛错；`consistency_issues` 是规则版校验（MVP 边界、验证方式），
   它是校验，不是重新生成。
6. **局部重跑（§2.7）**：用户说"只改功能方案" → `item_for_section` 定位
   T3 → `only={"features"}` 只重跑 T3 → 重新组装，其余部分原样沿用。
