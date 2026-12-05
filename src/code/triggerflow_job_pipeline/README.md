# TriggerFlow 招聘抽取项目

## 目的

用 Agently TriggerFlow 的“命名事件”推进方式，实现与 LangGraph 项目相同的 6 阶段 / 8 节点招聘信息抽取流水线，便于对照两种运行节奏。

## 功能

- `START → split`：切分后发出 `basic_ready / salary_ready / requirements_ready`。
- 三个抽取 handler 并发执行，分别发出 `*_done`。
- `merge_gate` 计数 3/3 后发出 `all_extracted`，再进入 `merge`。
- `structure` 发出 `structure_passed` 或 `structure_failed`；失败只重发对应组的 `*_ready`。
- `business` 发出 `business_passed`、`business_failed` 或 `evidence_missing`。
- `human_review` 演示版直接标记 `human_review`；生产环境可改用 `async_pause_for` 等待人工。
- `deliver` 通过 `set_result` 产出最终结果。

## 使用方式

在项目根目录（`AgentArchitect`）执行：

```powershell
uv pip install --python .venv\Scripts\python.exe -r src/code/requirements.txt
python -m src.code.triggerflow_job_pipeline.main --text "招聘原文"
python -m src.code.triggerflow_job_pipeline.main --file job.txt
```

不传参数时使用内置样例。运行前需要根目录 `.env` 中包含 `AGENT_PROVIDER`、`AGENT_MODEL`、对应 `*_API_KEY` 和 `AGENT_BASE_URL`。

## 事件目录

| 事件 | 处理 | 之后发出 |
| --- | --- | --- |
| `START` | `split` | `basic_ready / salary_ready / requirements_ready` |
| `*_ready` | 对应组抽取 | `*_done` |
| `*_done` | `merge_gate` 计数 | 3/3 时 `all_extracted` |
| `all_extracted` | `merge` | `merged` |
| `merged` | `structure` | `structure_passed` / `structure_failed` |
| `structure_failed` | `repair_router` | 对应组 `*_ready`；超预算 `retry_exhausted` |
| `structure_passed` | `business` | `business_passed` / `business_failed` / `evidence_missing` |
| `evidence_missing` | `human_review` | `review_done` |
| `business_passed` / `business_failed` / `review_done` / `retry_exhausted` | `deliver` | 结果写入 execution |

## 与 LangGraph 项目的差别

- 没有轮末屏障：`merge` 是否开始由 `all_extracted` 决定，而不是由轮次决定。
- 汇聚需要计数：`merge_gate` 维护 `done` 字典，3/3 才放行。
- 分支与循环写在事件上：`structure_failed` 重新发 `salary_ready`，只重跑对应组。
