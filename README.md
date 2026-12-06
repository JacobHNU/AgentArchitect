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

配套图表在 [`images/`](images/)：四层责任流程图、招聘案例两种流程对比、LangGraph 分轮 / TriggerFlow 事件推进、05 简报 DAG 与产品架构（SVG + drawio 源文件）。

## 目录结构

```
├── notebooks/   课程笔记本
│   ├── 01Agent-Architect.md       # 课程总览：责任递进、五层 Runtime 责任地图、六阶段课程路线
│   ├── 02环境安装.ipynb
│   ├── 03单次模型请求与结构化输出控制.ipynb
│   ├── 04多步流程编排与条件分支.ipynb
│   └── 05科技新闻简报实战.ipynb
├── src/         契约配置代码
│   ├── contract_config.py        # YAML 业务契约加载器：加载、编译 output spec、与 pydantic 守卫做漂移检查
│   ├── config/job_posting.yaml   # 招聘信息抽取契约（角色、缺失值策略、规则、输出结构）
│   └── code/                     # 课程可运行实现
│       ├── shared/                   # 04 共用模块：契约、LLM 调用、切分/合并、结构/业务验收
│       ├── langgraph_job_pipeline/   # 04 LangGraph 实现：superstep 分轮推进，条件边重试
│       ├── triggerflow_job_pipeline/ # 04 Agently TriggerFlow 实现：命名事件驱动，计数汇聚门
│       ├── news_briefing/            # 05 科技新闻简报：多源采集 → LLM 标注 → 去重排序 → 摘要渲染
│       └── requirements.txt
└── images/      图表资源（SVG / PNG / drawio 源文件）
```

## 运行环境

- Python 3.10+
- 依赖：笔记本用 `openai`、`python-dotenv`、`pydantic`、`pyyaml`；`src/code/` 双实现另需 `langgraph`、`agently`，一次性安装：`pip install -r src/code/requirements.txt`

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
