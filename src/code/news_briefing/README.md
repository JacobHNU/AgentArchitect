# 科技新闻简报

## 目的

每天早上自动生成一份科技新闻简报：10–12 条标题，按类别排序，同时输出 txt、Markdown 和 JSON。

## 功能

- 多源采集：RSS、Hacker News 和本地 demo fixture；
- 统一契约：所有源映射为 `NewsItem`，新增源只加 adapter；
- 规则去重：`news_id`、规范化 URL、标题指纹；
- LLM 标注：分类、重要性、`story_key`；
- 语义去重：按 `story_key` 聚类，代码选代表；
- 规则排序裁剪：类别 → 重要性 → 时间；总数/单类/单源配额；
- 并行摘要：短标题 + 摘要 + 原文 evidence，单条重试与降级；
- 人工确认：低置信度送审，支持 approve / edit / reject，checkpoint 暂停与恢复；
- 三格式输出：`txt`、`md`、`json`。

## 使用方式

在 `AgentArchitect` 根目录：

```powershell
uv pip install --python .venv\Scripts\python.exe -r src/code/requirements.txt

# 离线 demo，带 LLM
python -m src.code.news_briefing.main --demo

# 抓取真实源
python -m src.code.news_briefing.main --live

# 不调用 LLM，走规则降级
python -m src.code.news_briefing.main --demo --no-llm
```

输出默认写到 `AgentArchitect/outputs/briefing_YYYY-MM-DD.{txt,md,json}`。

## 配置

- `config/sources.yaml`：启用的源、类型、URL、条数；
- `config/categories.yaml`：7 类 + `other`、顺序、重要性分值、总量/单类配额；
- `config/output.yaml`：时间窗、候选上限、并发、摘要长度、输出目录、审核阈值与目录。

运行前根目录 `.env` 需要包含 `AGENT_PROVIDER`、`AGENT_MODEL`、对应 `*_API_KEY` 和 `AGENT_BASE_URL`。

## 人工确认

在标注之后、排序/摘要之前可以插入人工确认：

```powershell
# 交互模式：逐条 approve / edit / reject
python -m src.code.news_briefing.main --demo --review

# 队列模式：暂停，写出 checkpoint 和 decisions 模板
python -m src.code.news_briefing.main --demo --review-queue

# 编辑 decisions JSON 后恢复
python -m src.code.news_briefing.main --resume-review outputs/review/checkpoint_YYYY-MM-DD.json --decisions outputs/review/decisions_YYYY-MM-DD.json
```

默认只把 `confidence < review_threshold` 的条目送审，阈值在 `config/output.yaml`；`--review-all` 可以全部送审，`--review-threshold` 可临时覆盖。

注意：模型通常给出 0.85–0.95 的 confidence，默认阈值 0.7 下 `--review` 可能直接跳过。需要逐条确认时用 `--review-all`，例如：

```powershell
python -m src.code.news_briefing.main --demo --review --review-all
```

- `edit` 改 category / importance / story_key，置信度置为 1.0；
- `reject` 把该条从后续排序和摘要中移除；
- 决议追加写入 `outputs/review/review_log_YYYY-MM-DD.jsonl`；
- checkpoint 保存 items + labels + stats，恢复时不再重新采集和标注。

TriggerFlow 的 `async_pause_for` / `async_continue_with` 是同一语义的框架实现；当前 CLI 用 checkpoint + decisions 文件模拟 pause/resume，后续换成 TriggerFlow 时只需替换这一层驱动。

## 测试

```powershell
python -m pytest src/code/news_briefing/tests -q
```

当前 8 个测试：5 个规则测试 + 3 个审核门禁测试。

## 设计要点

- **LLM 打标签，代码守规则**：模型只输出 category / importance / `story_key` / 摘要；排序、裁剪、去重、幂等由代码负责。
- **先裁剪再摘要**：只给最终 10–12 条生成摘要，避免为会被丢弃的新闻浪费调用。
- **evidence 可追溯**：摘要必须带原文子串，校验失败重试或降级。
- **类别多样性**：裁剪时每个有内容的类别至少保留一条，再按排序填充。
- **失败隔离**：单源失败跳过，单条摘要失败只重试该条。
- **人工确认是可选门禁**：只拦低置信度条目，不阻断正常链路；暂停时保存 checkpoint，恢复不重跑采集和标注。
