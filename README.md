# AgentArchitect — AI Agent 架构师学习笔记

系统学习 AI Agent 工程化的课程笔记与代码实践：从**一次稳定的模型请求**出发，经过**结构化输出控制**，走向**多步流程编排与条件分支**。

## 内容导航

| 笔记本                                                                         | 主题               | 关键内容                                                                                                                                                                                                                       |
| ------------------------------------------------------------------------------ | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [01 课程总览](notebooks/01Agent-Architect.md)                                    | 全课程责任地图     | 从单次请求到 Agent 任务的四阶段责任递进；五层 AI Runtime 责任地图；六阶段课程路线（01-26）                                                                                                                                     |
| [02 环境安装](notebooks/02环境安装.ipynb)                                         | 开发环境与调用验证 | `.env` 统一配置（`AGENT_PROVIDER` / `AGENT_MODEL`）、OpenAI 兼容端点单次请求与流式输出验证                                                                                                                               |
| [03 单次模型请求与结构化输出控制](notebooks/03单次模型请求与结构化输出控制.ipynb) | 一次请求的责任闭环 | 四层责任架构（消费者契约 → 请求控制 → 模型与供应商 → 宿主系统）；五步流程（定契约 → 促生成 → 做解析 → 做验收 → 收结果）；pydantic 契约源与 strict JSON Schema；`plain / json_object / json_schema` 三档促生成对照实验 |
| [04 多步流程编排与条件分支](notebooks/04多步流程编排与条件分支.ipynb)             | 从一次请求到工作流 | 编排六个概念（流程、节点、依赖、状态、事件、调度）；LangGraph（superstep 分轮推进）与 Agently TriggerFlow（命名事件驱动）的多步编排与条件分支对照                                                                              |
| [05 科技新闻简报实战](notebooks/05科技新闻简报实战.ipynb)                         | 综合实战           | 需求与验收 → DAG 流程分析 → 五层产品架构；契约优先 + Adapter 模式；LLM 打标签（分类/重要性/`story_key`）、代码守规则（排序/裁剪）；先裁剪再摘要 + evidence 证据校验；txt / md / json 三格式交付                                    |
| [06 模型如何规划并调用工具](notebooks/06模型如何规划并调用工具.ipynb)             | Function calling 回路 | 应用级契约（`ActionProposal / ActionCall / Observation / LoopState`）；显式 while 与 TriggerFlow 两种回路；ModelRequest 生命周期；ToolResolver；审批暂停恢复；真实 LLM + Bing News RSS + 网页抓取 |
| [07 管理 Agent 的行动能力](notebooks/07管理Agent的行动能力.ipynb)                   | Action Manager      | 把 action 归一为 `name / description / args / func`；`register` 与装饰器；按名称读取单个/一组工具说明；统一调用并接回 `Observation`；工具爆炸与非函数 action 的后续问题 |
| [08 MCP 协议（上）：Server、Client 与 Host](notebooks/08MCP协议（上）——Server、Client与Host.ipynb) | MCP 协议 | 从本地 action 到外部能力；Host / Client / Server 职责；fastmcp 最简 Server / Client（`initialize / tools/list / tools/call`）；Tools / Resources / Prompts 三类原语；传输、鉴权透传与协议语言分离 |
| [09 MCP 协议（下）：将 MCP 融入智能体行动力 & MCP 生态探讨](notebooks/09MCP协议（下）——将MCP融入智能体行动力与MCP生态探讨.ipynb) | Host 侧整合 | `MCPToolAdapter` 把 tool 对齐成 07 的 `ActionSpec` 并注册进 `ActionManager`（唯一的目录；命名空间、冲突、刷新、失效）；`bridge` 把 `call_tool` 收敛为 `Observation`，错误分四层；palette 权限过滤与远程写工具审批；HTTP 部署、鉴权透传（Bearer + scope + executed_as 审计）与进度/取消/清单通知；MCP 生态与安全检查清单 |
| [10 代码及指令运行能力与受控的执行环境（沙盒）](notebooks/10代码及指令运行能力与受控的执行环境沙盒.ipynb) | 代码执行与沙盒 | 模型生成代码的通用入口；名单过滤只决定放行；Docker 边界（文件/网络/进程/资源/时长）；AST 白名单五规则；runner 结果协议；五要件证据验收 |
| [11 实战：接入 IM 的团建规划 Agent](notebooks/11实战：接入IM的团建规划Agent.ipynb) | 企业级实战 | 飞书长连接 + 卡片流式（真实联调 4 轮）；高德 MCP 工具池（12 工具，`amap_check` 五步实测）；收敛 ReAct（澄清上限/重复拒绝/预算）；`data.json` / `meta.json` 会话隔离与跨轮修订；证据收割、audit/trace 可观测性与指标统计 |
| [12 模型驱动的决策模式及复杂回路设计（上）](notebooks/12模型驱动的决策模式及复杂回路设计（上）——从一次生成到任务计划.ipynb) | 决策回路 | 一次生成 vs 一拆多（同尺对比 2083→3160 字）；行动拆解与计划驱动循环（上游摘要、失败隔离）；程序组装与局部重跑（只重跑 T3）；Routing 意图识别（四模式、置信度兜底、侧重注入九步链路，真跑 technical 0.95） |
| [13 模型驱动的决策及复杂回路设计（下）](notebooks/13模型驱动的决策及复杂回路设计（下）.ipynb) | 计划与任务状态板 | 逐轮澄清、计划转任务、依赖调度、失败恢复，以及按交付物选择和编排章节。[运行说明](src/code/plan_loop_agent/README.md) |

配套图表在 [`images/`](images/)：四层责任流程图、招聘案例两种流程对比、LangGraph 分轮 / TriggerFlow 事件推进、05 简报 DAG 与产品架构、07 行动回路 / 动态装载 / 生命周期、08 MCP 架构 / Client 时序 / Client 流程 / 四层错误、09 Host 整合总览 / 远程调用 / 命名空间与刷新、10 三类能力与通用入口 / 候选指令生命周期、11 IM Agent 架构 / 高德挂载时序 / Manager 每轮链 / 飞书一轮时序 / 接入流程 / ReAct 决策 / 沙盒接缝、12 一拆多九步链路（SVG）。

## 目录结构

```
├── notebooks/   课程笔记本
│   ├── 01Agent-Architect.md       # 课程总览：责任递进、五层 Runtime 责任地图、六阶段课程路线
│   ├── 02环境安装.ipynb
│   ├── 03单次模型请求与结构化输出控制.ipynb
│   ├── 04多步流程编排与条件分支.ipynb
│   ├── 05科技新闻简报实战.ipynb
│   ├── 06模型如何规划并调用工具.ipynb
│   ├── 07管理Agent的行动能力.ipynb
│   ├── 08MCP协议（上）——Server、Client与Host.ipynb
│   ├── 09MCP协议（下）——将MCP融入智能体行动力与MCP生态探讨.ipynb
│   ├── 10代码及指令运行能力与受控的执行环境沙盒.ipynb
│   ├── 11实战：接入IM的团建规划Agent.ipynb
│   ├── 12模型驱动的决策模式及复杂回路设计（上）——从一次生成到任务计划.ipynb
│   └── 13模型驱动的决策及复杂回路设计（下）.ipynb
├── src/         契约配置代码
│   ├── contract_config.py        # YAML 业务契约加载器：加载、编译 output spec、与 pydantic 守卫做漂移检查
│   ├── config/job_posting.yaml   # 招聘信息抽取契约（角色、缺失值策略、规则、输出结构）
│   └── code/                     # 课程可运行实现
│       ├── shared/                   # 04 共用模块：契约、LLM 调用、切分/合并、结构/业务验收
│       ├── langgraph_job_pipeline/   # 04 LangGraph 实现：superstep 分轮推进，条件边重试
│       ├── triggerflow_job_pipeline/ # 04 Agently TriggerFlow 实现：命名事件驱动，计数汇聚门
│       ├── news_briefing/            # 05 科技新闻简报：多源采集 → LLM 标注 → 去重排序 → 摘要渲染
│       ├── research_agent/           # 06 ReAct 回路：契约、请求生命周期、TriggerFlow、真实 LLM 工具调用
│       ├── action_manager/           # 07 Action Manager：注册、信息读取、统一调用
│       ├── mcp_intelligence/         # 08 MCP 最小联调：fastmcp Server / Client / Observation 映射
│       ├── mcp_agent/                 # 09 Host 侧整合：适配器、同步进 ActionManager、调用桥、两个 Server、HTTP 部署与鉴权、混合 ReAct 回路
│       ├── sandbox/                   # 10 代码沙盒：过滤器、AST 检查、Docker 执行、证据验收
│       ├── feishu_agent/             # 11 实战：飞书长连接、收敛 ReAct、高德 MCP、卡片流式、会话存储与审计
│       ├── product_agent/            # 12 决策回路：契约、拆解表、计划驱动循环、程序组装、Routing 意图识别
│       ├── plan_loop_agent/          # 13 Plan、任务状态板、模板与交付验收
│       └── requirements.txt
└── images/      图表资源（SVG / PNG / drawio 源文件）
```

## 运行环境

- Python 3.10+
- 依赖：笔记本用 `openai`、`python-dotenv`、`pydantic`、`pyyaml`；`src/code/` 双实现另需 `langgraph`、`agently`、`fastmcp`、`jsonschema`，一次性安装：`pip install -r src/code/requirements.txt`

## 运行 src/code 流水线

在项目根目录执行（`.env` 配置见 [02 环境安装](notebooks/02环境安装.ipynb)）：

```bash
python -m src.code.langgraph_job_pipeline.main --text "招聘原文"
python -m src.code.triggerflow_job_pipeline.main --text "招聘原文"
```

不传参数时使用内置样例；两种实现的对照说明见各自目录下的 README。

05 简报流水线（`--demo` 离线样例 / `--live` 抓真实源 / `--no-llm` 规则降级）：

```bash
python -m src.code.news_briefing.main --demo
```

测试：`python -m pytest src/code/news_briefing/tests`。生成结果默认写入 `outputs/`（已被 `.gitignore` 排除）。

06 ReAct 回路与 07 Action Manager：

```bash
python -m src.code.research_agent.main          # E1/E2/E4/E7/E9 离线演示
python -m src.code.research_agent.live --goal "调研 OpenAI 最近发布的模型" --max-steps 4
python -m src.code.action_manager.example       # 07 完整样例
```

测试：`python -m pytest src/code/research_agent/tests src/code/action_manager/tests`。

08 MCP 最小联调（Client 拉起 stdio Server，跑通 `initialize → tools/list → tools/call`，结果映射为 `Observation`）：

```bash
python -m src.code.mcp_intelligence.main
```

测试：`python -m pytest src/code/mcp_intelligence/tests`。

09 Host 侧整合（两个 stdio Server → 适配 → 注册进 ActionManager → 统一调用 → 四层错误 → 失效；本地 + 远程混合 + ReAct 回路 + 远程写工具审批）：

```bash
python -m src.code.mcp_agent.main
```

测试：`python -m pytest src/code/mcp_agent/tests`（与 06 / 08 的测试目录分开运行：它们都有 `test_loop.py`，同一次 pytest 收集会报 import file mismatch）。

09 附加演示（HTTP 部署 + 鉴权透传，spawn 子进程与端口监听，请用终端运行）：

```bash
python -m src.code.mcp_agent.http_demo
```

10 代码沙盒（候选指令 → 预处理/指纹 → AST 白名单 → Docker 执行 → 五要件验收；测试不依赖 Docker，live 一项需要引擎与 `agent-sandbox:3.12` 镜像，缺失自动 skip；镜像构建与手动冒烟见 `src/code/sandbox/README.md`）：

```bash
python -m pytest src/code/sandbox/tests
```

11 实战：接入 IM 的团建规划 Agent（离线演示零凭据；接真实飞书需 `.env` 四件套 + 高德 key，逐步检查器见 `feishu_check` / `amap_check`）：

```bash
python -m src.code.feishu_agent.demo          # 离线三轮演示
python -m src.code.feishu_agent.feishu_check  # 飞书凭据实测（tenant_access_token）
python -m src.code.feishu_agent.amap_check    # 高德 MCP 接入实测（五步）
python -m src.code.feishu_agent.metrics       # 评测指标：成功率/步数/耗时/工具失败
python -m pytest src/code/feishu_agent/tests  # 40 个离线测试（单独运行）
```

12 模型驱动的决策模式及复杂回路设计（上）：需求 → 意图识别 → 拆解循环 → 组装成文档（真实模型需 `.env` 模型接入，离线测试零凭据）：

```bash
python -m src.code.product_agent.demo         # 意图识别 + 九步拆解生成（`--ask` 换用户输入）
python -m src.code.product_agent.demo --mode once    # 第 1 章基线：一次请求生成
python -m pytest src/code/product_agent/tests # 34 个离线测试（单独运行）
```
