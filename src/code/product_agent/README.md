# product_agent：从用户需求到产品设计文档（第 12 课 第 1–2 章）

对应 notebook《12 模型驱动的决策模式及复杂回路设计（上）》第 0–2 章：
以"AI 会议行动项跟进助手"为贯穿案例，走通 §2.0 的**九步执行链路**——
需求 → 模型请求 → 产品计划 → 有结构的产品计划 → 先定行动拆解 →
行动项 → 循环生成 → 组装 → 最终文档。

模型与工程的分工：模型只做"写某一部分"的局部生成（步骤 2/3/4/7）；
拆解表、依赖顺序、组装、验收全部由程序裁决（步骤 5/6/8/9）。

## 模块结构

| 文件             | 职责                                                                                                                                                 | 课程位置                          |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------- |
| `contracts.py` | `RequirementBrief`（需求四块）、`ProductSection/ProductPlan`（8 部分契约）、`ActionItem`（七字段）、`ItemOutput/ItemState/PipelineRunResult` | §1.2、§2.1、§2.2、§2.4、§2.5 |
| `decompose.py` | T1–T4 默认拆解（按决策依赖）、`topological_order`、`item_for_section`                                                                           | §2.3 步骤 5、§2.4 步骤 6        |
| `model.py`     | `SectionGenerator`：一次生成 + 行动项两种请求；spec + pydantic 双层校验；`requester` 注入点                                                      | §1.3、§2.5                      |
| `generate.py`  | `generate_once` 基线、`run_items` 计划驱动的循环（顺序引擎，参考实现）                                                                           | §1.3、§2.5 步骤 7               |
| `flow.py`      | `run_items_flow` 行动项循环的 **Agently TriggerFlow 工作流**（默认引擎，04 课同款 API）                                                          | §2.5、第 04 课                  |
| `assemble.py`  | `assemble`（缺/短直接报错）、`to_markdown`、`consistency_issues`                                                                               | §2.6 步骤 8、§2.7 步骤 9        |
| `pipeline.py`  | `run_pipeline(decision=, plan=)` 九步编排（接 Routing/Plan）、`rerun_section`（自动沿用决策）局部重跑回流                                        | §2.0、§2.7、§3.3、§4.3        |
| `plan.py`      | `make_plan` Plan 文书生成、`derive_items` 计划编译成行动项子集                                                                                   | §4.2–§4.4                      |
| `routing.py`   | `recognize_intent` 意图识别、`MODE_EMPHASIS` 侧重映射、`emphasis_block` 注入生成                                                               | §3.1–§3.3                      |
| `case.py`      | 第 0 章案例的需求描述                                                                                                                                | §2.1 步骤 1                      |
| `demo.py`      | 真实运行入口（`--mode split / once / compare / plan`，`--ask` 换用户输入）                                                                       | —                                |

## 运行指南

### 前置条件

| 项       | 要求                                                                                                | 说明                                                                                                 |
| -------- | --------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| Python   | 3.11+，课程`.venv`                                                                                | 依赖`agently` / `pydantic` / `python-dotenv`（已在 requirements）                              |
| 工作目录 | **必须在仓库根目录**执行命令                                                                  | `python -m src.code.…` 依赖 cwd 下的 `src` 包；在 `notebooks/` 里跑会 `ModuleNotFoundError` |
| 模型配置 | `.env` 中 `AGENT_PROVIDER=openai` + `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL` | 缺失时启动即报`RuntimeError`（提示语同 `LLM_CONFIG_HINT`）；离线测试不受影响                     |
| 凭据安全 | `.env` 不入库                                                                                     | 本模块不接飞书/高德，不需要那两类 key                                                                |

### 离线测试（不碰网络，任何机器可跑）

```bash
python -m pytest src/code/product_agent/tests -q
```

### 四种真实运行模式

所有命令都在**仓库根目录**执行；产物写入 `outputs/product_agent/`（git-ignored）。

| 命令                     | 做什么                                                        | 请求次数   | 对应章节       |
| ------------------------ | ------------------------------------------------------------- | ---------- | -------------- |
| `--mode once`          | 第 1 章基线：一次请求生成完整八部分                           | 1          | §1.3          |
| `--mode split`（默认） | 意图识别 + 九步拆解生成，完整交付                             | 1 + 4      | §2–§3       |
| `--mode compare`       | once 与 split 都跑，打印逐部分字数对比表                      | 5          | §1.4 vs §2.5 |
| `--mode plan`          | **路由 → Plan 文书 → 只按计划执行覆盖部分**，部分交付 | 2 + 3 左右 | §3–§4       |

`--ask "…"` 换用户输入（Routing 与 Plan 都以它为判断依据）；不带 `--ask` 时用内置的模糊输入（预期路由 full）。

### Plan 模式分步说明

```bash
python -m src.code.product_agent.demo --mode plan \
  --ask "先帮我论证一下这个产品值不值得做，预算大概多少。"
```

1. **路由**：`recognize_intent(ask)` → 打印 `mode / confidence`（§3.2）；
2. **Plan 文书**：`make_plan` 一次结构化请求 → 终端打印本次目标、讨论重点、覆盖部分、**暂不展开**、需要确认（≤2 个）、交付形式、验收标准——到这里就是 §4.1 的"先停在计划"；
3. **按计划执行**：`derive_items` 把文书编译成行动项子集（未覆盖的任务不发请求），逐项生成 → `DeliveryDocument` 部分交付；
4. **产物**：`outputs/product_agent/<时间戳>_计划交付.md`——覆盖正文 + 暂不展开 + 待确认问题，缺口可见不伪装完成。

想在代码里调用（ notebook / 脚本）：

```python
from src.code.product_agent.case import MEETING_ASSISTANT_BRIEF, DEFAULT_TITLE
from src.code.product_agent.routing import recognize_intent
from src.code.product_agent.plan import make_plan
from src.code.product_agent.pipeline import run_pipeline

decision = recognize_intent("值不值得做？预算大概多少。",
                            case_text=MEETING_ASSISTANT_BRIEF.background)
plan = make_plan(MEETING_ASSISTANT_BRIEF, user_text="值不值得做？预算大概多少。",
                 decision=decision)                     # 先停在计划
run = run_pipeline(MEETING_ASSISTANT_BRIEF, title=DEFAULT_TITLE,
                   decision=decision, plan=plan)        # 确认后再执行
print(run.document)                                     # 部分交付 markdown
```

 Routing 侧重的代码接线（`decision → emphasis_block → 每个行动项 payload`，
只影响篇幅不影响结构；决策留痕 `run.decision` / `run.plan_document`，
`rerun_section` 默认沿用）见 [routing.py](routing.py) / [pipeline.py](pipeline.py)。

### 常见问题

- **`ModuleNotFoundError: No module named 'src'`**：cwd 不在仓库根——回到根目录再跑；
- **`RuntimeError: 未配置真实模型…`**：`.env` 缺 provider 变量，按上表补齐；
- **单次跑多久**：mimo-v2.6-flash 实测 `--mode plan` 约 2–4 分钟（请求 5–6 次），`--mode compare` 约 4–6 分钟；
- **为什么每次 Plan 覆盖不一样**：覆盖范围由当次输入与模型判断决定（实测同一段代码两次运行分别覆盖 6 / 7 部分）——结构固定、内容每次具体；
- **执行引擎**：`--engine flow`（默认，Agently TriggerFlow 工作流）与 `--engine loop`（顺序循环）同一契约双后端；Jupyter 内核里请用 `await run_pipeline_async(...)`（`asyncio.run` 在运行中的事件循环里不可用）。

文档写入 `outputs/product_agent/`（不入库）。实测对比（2026-12-12，mimo-v2.6-flash）：
一次生成 8 部分合计 2057 字（每部分 233–297 字），拆解生成合计 3628 字
（每部分 315–598 字）——同样 150–400 字的长度要求下，粒度决定深度。

## 设计要点

1. **步骤 5 不进 ReAct Loop（§2.3）**：ReAct 适合"路径不确定、边做边看"；
   本场景"目标明确、但单次输出不够深"，拆解在执行前由程序固化
   （`decompose._DEFAULT_ITEMS`），结果稳定、可校验、可重试。
2. **行动项七字段（§2.4）**：`id/goal/sections/depends_on/input_spec/output_spec/acceptance`——字段缺失的行动项一定在组装时暴露。
3. **三个长度问题（§2.0）**：上游只传概要（`summaries`，不传全文）；
   每任务独立 `input_spec`/`output_spec`；输出长短由 pydantic 字段约束兜底。
4. **失败隔离（§2.5）**：单任务应用级重试（默认 2 次）耗尽 → `blocked`；
   依赖它的行动项不再请求、直接 blocked；重跑只补缺的部分。
5. **组装是程序的事（§2.6）**：`assemble` 原样保留局部结果，缺部分/过短
   直接抛错；`consistency_issues` 是规则版校验（MVP 边界、验证方式），
   它是校验，不是重新生成。
6. **局部重跑（§2.7）**：用户说"只改功能方案" → `item_for_section` 定位
   T3 → `only={"features"}` 只重跑 T3 → 重新组装，其余部分原样沿用。
