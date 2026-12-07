# 06 研究 Agent：ReAct 回路最小实现

## 目的

跑通 06 课从 function calling 到可治理工具回路的完整实验：

- **E1**：显式 `while` 循环，完成 `Action → Observation → 再提案 → Final`；
- **E2**：用 TriggerFlow 保存状态、事件与回边，行为与 E1 一致；
- **E3**：非法工具、非法参数、工具异常都转成 `Observation(ok=False)`；
- **E4**：ModelRequest 生命周期，包含上下文投影、预算、请求级重试；
- **E5**：Thought 只做审计，不进入业务命令；
- **E6**：应用工具契约与原生 function calling 协议对照；
- **E7**：ToolResolver 权限前置过滤、召回与 palette；
- **E8**：多动作并发执行（v1 循环仍默认单动作）；
- **E9**：写工具审批、暂停、checkpoint 与恢复；
- **E10**：最终答案里的链接必须来自 observation；
- **E11**：换模型评测 harness，比较成功率与引用违规；
- **E12**：真实 LLM（AgentlyModel）+ Bing News RSS + 网页抓取的真实回路。

离线测试使用 `ScriptedModel` 固定提案，保证确定性；真实模型通过 `live.py` 运行，配置读取 `.env` 的统一入口。

## 环境要求

- Python 3.12
- 主要依赖：`agently`（4.1.4.11）、`pydantic`（2.x）、`httpx`、`python-dotenv`、`pytest`

如果依赖缺失：

```powershell
python -m pip install agently pydantic httpx python-dotenv pytest
```

## 快速开始

所有命令都在项目根目录执行：

```powershell
cd G:\2026\12December\AgentArchitect
```

方式一：激活虚拟环境。

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest src\code\research_agent\tests -q
```

方式二：不激活，直接指定解释器（推荐，避免 PowerShell 执行策略问题）。

```powershell
.\.venv\Scripts\python.exe -m pytest src\code\research_agent\tests -q
```

## 功能与用法

### 1. 离线演示：E1 / E2 / E4 / E7 / E9

```powershell
.\.venv\Scripts\python.exe -m src.code.research_agent.main
```

会依次打印：

- E1 显式 `while` 循环；
- E2 TriggerFlow 事件链与 `E1/E2 一致: True`；
- E4 模型请求次数与重试次数；
- E7 工具召回结果；
- E9 审批暂停与拒绝。

### 2. 显式循环 `run_loop`

```python
import asyncio
from src.code.research_agent.dispatcher import Dispatcher
from src.code.research_agent.loop import run_loop
from src.code.research_agent.model import ScriptedModel
from src.code.research_agent.tools import SearchNewsTool, ToolRegistry

state = asyncio.run(
    run_loop(
        "调研 OpenAI 最近发布的模型",
        ScriptedModel([...]),  # 或 AgentlyModel / RequestRunner
        Dispatcher(ToolRegistry([SearchNewsTool()])),
        max_steps=6,
        require_citations=True,
    )
)
print(state.status, state.step, state.final_answer)
```

停止条件：`final`、`max_steps`、重复 `(action, arguments)`、模型异常。

### 3. TriggerFlow `run_flow`

```python
from src.code.research_agent.flow import run_flow

state, events = asyncio.run(run_flow(goal, model, dispatcher))
```

- 返回 `(LoopState, list[FlowEvent])`；
- 事件链：`model_requested → action_proposed → action_validated → tool_executed → observation_added → model_requested`；
- 行为与 E1 一致，测试 `test_flow.py` 会对比两者。

### 4. ModelRequest 生命周期 `RequestRunner`

```python
from src.code.research_agent.request import RequestBudget, RequestRunner

runner = RequestRunner(
    model,
    registry,
    budget=RequestBudget(max_model_calls=12, max_input_chars=12000, max_output_chars=4000),
    max_retries=2,
    allowed={"search_news", "fetch_page"},
)
state = asyncio.run(run_loop(goal, runner, dispatcher))
print(runner.stats.requests, runner.stats.retries, runner.stats.last_error)
```

- 模型输出异常/类型错误/超长 → 请求级重试并回填 feedback；
- 工具失败 → 转 observation，不触发请求重试；
- `build_model_view` 负责状态投影、observation 裁剪和工具可见性过滤。

### 5. 真实 LLM + 真实工具（E12）

配置项目根目录 `.env`：

```text
AGENT_PROVIDER=openai
OPENAI_API_KEY=...
OPENAI_BASE_URL=...
OPENAI_MODEL=...
```

运行：

```powershell
.\.venv\Scripts\python.exe -m src.code.research_agent.live --goal "调研 OpenAI 最近发布的模型" --max-steps 4
```

可选参数：

- `--max-steps`：最大轮数；
- `--no-citations`：调试用，不要求最终答案的链接来自 observation。

真实工具：

- `search_news`：Bing News RSS（真实新闻标题、链接、摘要、来源）；
- `fetch_page`：httpx 抓取真实网页并清洗正文。

模型仍只输出 `ActionProposal`，工具由应用 `Dispatcher` 执行，所以白名单、参数校验、超时、错误转 observation 全部复用。

### 6. 原生 function calling 协议对照 `native.py`

```python
from src.code.research_agent.native import (
    contract_coverage,
    parse_openai_tool_call,
    to_openai_tools,
)

tools = to_openai_tools(registry.specs())          # OpenAI tools 结构
call = parse_openai_tool_call(raw_tool_call, step=1)
report = contract_coverage(registry.specs())       # 字段覆盖 / 丢失项
```

结论：原生协议能表达 `name / description / parameters`，但表达不了 `side_effect / timeout_s / tags / allowed`。

### 7. 工具发现 `ToolResolver`

```python
from src.code.research_agent.resolver import ToolResolver

palette = ToolResolver(registry.specs(), allowed={"search_news", "fetch_page"}).resolve(
    "论文 paper", top_k=4
)
print(palette.names)
prompt_tools = palette.prompt_payload()
```

- 权限过滤在召回之前；
- `prompt_payload()` 只输出 `name / description / parameters`，不包含 tags。

### 8. 多动作并发 `execute_many`

```python
observations = await dispatcher.execute_many(calls, concurrency=3)
```

- 返回顺序与输入一致；
- 单个命令失败只影响自己的 observation；
- v1 循环仍是一轮一个 action，需要并行时显式调用。

### 9. 写工具审批与恢复

```python
from src.code.research_agent.approval import ApprovalPolicy, load_checkpoint, save_checkpoint
from src.code.research_agent.loop import resume_loop, run_loop

policy = ApprovalPolicy(required_tools={"send_email"})
state = await run_loop(goal, model, dispatcher, approval=policy)

if state.status == "paused":
    checkpoint = save_checkpoint(state)          # 可 JSON 序列化，落到文件/数据库
    restored = load_checkpoint(checkpoint)
    state = await resume_loop(
        restored, approved=True, model=model, dispatcher=dispatcher, approval=policy
    )
```

- 未决定时返回 `status="paused"` 和 `pending_action`，不执行工具；
- 批准则执行；拒绝则生成 `approval_rejected` observation。

### 10. 评测 harness

```python
from src.code.research_agent.eval import GoldenCase, compare_reports, evaluate

cases = [GoldenCase(name="case1", goal=goal, proposals=[...])]
strong = evaluate("strong", cases, lambda case: ScriptedModel(case.proposals), make_dispatcher)
weak = evaluate("weak", cases, weak_model_factory, make_dispatcher)
print(compare_reports(strong, weak, min_success_delta=0.2))
```

输出：成功率、平均步数、引用违规数、强弱对比和 winner。

## 结构

```text
src/code/research_agent/
├── contracts.py      # ActionProposal / ActionCall / Observation / LoopState
├── tools.py          # 工具注册表与 mock 工具
├── dispatcher.py     # 校验、执行、并发批处理
├── model.py          # ModelAdapter / ScriptedModel
├── loop.py           # E1/E3/E10 + E9 暂停恢复
├── request.py        # E4 ModelRequest 生命周期
├── flow.py           # E2 TriggerFlow 版本
├── native.py         # E6 原生 function calling 适配
├── resolver.py       # E7 ToolResolver / ToolPalette
├── approval.py       # E9 审批策略与 checkpoint
├── eval.py           # E11 评测 harness
├── llm.py            # E12 真实 LLM 适配（AgentlyModel）
├── live_tools.py     # E12 Bing News RSS + httpx 抓取
├── live.py           # E12 真实回路入口
├── main.py           # 离线演示入口
├── README.md
└── tests/
    ├── test_loop.py         # E1/E3/E10
    ├── test_request.py      # E4
    ├── test_flow.py         # E2
    ├── test_thought.py      # E5
    ├── test_native.py       # E6
    ├── test_resolver.py     # E7
    ├── test_multi_action.py # E8
    ├── test_approval.py     # E9
    ├── test_eval.py         # E11
    ├── test_llm.py          # E12 适配层（离线）
    └── test_live_tools.py   # E12 工具解析（离线）
```

## 测试覆盖

当前 59 个测试全部通过，测试默认不访问网络。

| 编号 | 测试 | 验证 |
| --- | --- | --- |
| E1 | 直接 final / search → fetch → final / max_steps / repeated_action | 循环与停止条件 |
| E3 | unknown_tool / invalid_arguments / tool_error | 错误转 observation |
| E10 | forged_citation / valid_citation / 中文标点 URL | 引用校验 |
| E2 | 与 E1 行为一致 / 事件序列 / 非法命令 / 停止条件 | TriggerFlow 回边 |
| E4 | 重试成功 / 重试耗尽 / 工具失败不重试 / 调用预算 / 状态投影 | ModelRequest 生命周期 |
| E5 | 可选、长度上限、签名不含 thought、ActionCall 拒绝 thought | Thought 只做审计 |
| E6 | schema 转换、tool_call 解析、非法 JSON、字段覆盖、tool 消息 | 原生协议对照 |
| E7 | tags 召回、权限前置过滤、top_k、palette 字段 | 工具发现 |
| E8 | 并发峰值、顺序保持、部分失败 | 多动作批处理 |
| E9 | 暂停、checkpoint 恢复、拒绝、只读不暂停 | 审批与恢复 |
| E11 | 强模型全过、弱模型更低、报告对比、空报告 | 评测口径 |
| E12 | normalize、非法输出、thought 截断、payload 投影 | 真实模型适配层（离线） |
| E12 | HTML 清洗、Bing 跳转还原、RSS 解析 | 真实工具解析（离线） |

按实验筛选：

```powershell
.\.venv\Scripts\python.exe -m pytest src\code\research_agent\tests -q -k "e4"
.\.venv\Scripts\python.exe -m pytest src\code\research_agent\tests -q -k "e2"
```

## 常见问题

- `ModuleNotFoundError: No module named 'src'`：命令必须在项目根目录 `G:\2026\12December\AgentArchitect` 执行。
- 找不到依赖：使用 `.\.venv\Scripts\python.exe`，或先执行 `python -m pip install ...`。
- `live.py` 提示未配置模型：检查根目录 `.env` 里的 `OPENAI_API_KEY / OPENAI_MODEL`；换 provider 时变量名随 `AGENT_PROVIDER` 变化。
- 搜索失败提示“返回不是 RSS”：Bing 只接受 `q + format=rss`，代码已固定这两个参数；网络异常会转成 `search_failed` observation。
- `citation_not_in_observations`：最终答案的链接必须逐字来自 observation，先让模型引用搜索结果里的 `url`；调试时可加 `--no-citations`。
- 测试通过但 live 失败：测试不访问网络；live 依赖模型接口和新闻站点可达。

## 设计边界

- `ActionCall` 是应用级命令，`provider_call_id` 只用于审计；
- `Observation` 是应用级结果，不依赖供应商 `role="tool"`；
- `thought` 只用于审计/排障，不参与权限判断，也不进入 `ActionCall`；
- 模型输出非法是“请求问题”，在 ModelRequest 层重试；
- 工具执行失败是“业务结果”，转成 observation 交给模型继续决策；
- 原生协议能表达 name/description/parameters，但表达不了 `side_effect / timeout_s / tags / allowed`；
- 权限过滤必须先于召回，未授权工具不进入 palette；
- 写工具默认暂停，批准才执行，拒绝则转 observation；
- 评测 harness 目前用 `ScriptedModel` 模拟强/弱模型，接入真实模型只需替换 factory；
- 真实工具已接入，但搜索配额、域名白名单、正文版权、事实核验和 Prompt 注入防护仍需生产化补齐。
