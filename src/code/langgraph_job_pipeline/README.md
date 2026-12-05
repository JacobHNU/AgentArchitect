# LangGraph 招聘抽取项目

## 目的

用 LangGraph 的“轮（superstep）”推进方式，实现 04 notebook 中 6 阶段 / 8 节点的招聘信息抽取流水线。

## 功能

- `split`：按字段语义切出基本信息、薪资、要求三组任务文本。
- 三路并行抽取：`extract_basic`、`extract_salary`、`extract_requirements` 在同一轮执行。
- `merge`：三路都结束后合并为 `JobPosting` 候选对象，等齐由轮末屏障保证。
- `structure`：pydantic 结构验收；失败时用条件边回到对应抽取组，最多 2 次。
- `business`：R1 薪资区间、R6 证据子串；业务矛盾拒绝，证据缺失转人工。
- `deliver`：输出 `status` 与可消费对象。

## 使用方式

在项目根目录（`AgentArchitect`）执行：

```powershell
uv pip install --python .venv\Scripts\python.exe -r src/code/requirements.txt
python -m src.code.langgraph_job_pipeline.main --text "招聘原文"
python -m src.code.langgraph_job_pipeline.main --file job.txt
```

不传参数时使用内置样例。运行前需要根目录 `.env` 中包含 `AGENT_PROVIDER`、`AGENT_MODEL`、对应 `*_API_KEY` 和 `AGENT_BASE_URL`。

## 与 notebook 的对应

| 04 notebook | 本项目 |
| --- | --- |
| N1 切分 | `split` |
| N2/N3/N4 并行抽取 | `extract_basic / extract_salary / extract_requirements` |
| N5 汇聚 | `merge` |
| N6 结构验收 | `structure` |
| N7 业务/证据验收 | `business` |
| N8 交付 | `deliver` |
| 结构失败只重试对应组 | `route_structure` 条件边 |
