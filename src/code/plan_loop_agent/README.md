# plan_loop_agent：先问清，再计划，再按状态板推进（第 13 课）

对应 notebook《13 模型驱动的决策及复杂回路设计（下）》三阶段回路。一句话：
**模型做判断，程序持状态；只拆文档任务，不执行外部动作。**

## 三阶段与代码映射

| 阶段          | 输入 → 输出                                  | 代码                                                       | 课程位置 |
| ------------- | --------------------------------------------- | ---------------------------------------------------------- | -------- |
| 1 Plan 模式   | 需求 → ask_user（每轮 ≤3）→ 自然语言计划书 | `plan_mode.PlanModeSession` / `render_plan_document`   | §2      |
| 2 Plan→任务  | 计划书 → 任务板（模型拆，程序建状态）        | `task_board.split_tasks`                                 | §3      |
| 3 状态板 Loop | 任务板 → 结果槽位                            | `loop.TaskBoardLoop`                                     | §4      |
| 4 交付        | 槽位 → 所选类型的文档                        | `pipeline.run_plan_loop`（按模板组装，默认产品设计八槽） | §5.1    |

模型请求统一走 Agently（`requester.JsonRequester`：`Agently.create_agent()` 链 +
output spec + pydantic `validate_handler` 双层校验，`requester` 注入可离线测试）。

## 关键契约

| 契约                               | 要点                                                                                                                                                                                                  |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AskUserItem / Suggestion`       | 一次问一件事；≤3 个建议、至多一个`recommand=true`（字段名按课程原样）                                                                                                                              |
| `PlanEditOp / PlanRoundOutput`   | 增量修改计划草稿（add/remove/edit 只写变化）；`is_plan_completed=true` 时 ask_user 必须为空                                                                                                         |
| `PlanDraft`                      | `plan_id: {主题: 细节}`；ops 由**程序**应用，edit/remove 引用不存在条目直接拒绝                                                                                                               |
| `Task / TaskBoard`               | `deliverable / done_when / result_slot` 三关键字段；`status / attempts` 由程序持有，模型不直接改；`TaskBoard.goal` 为自计划书抄录的冗余元信息（单文件自描述，权威目标在计划书——§2.9.4 分层） |
| `ReviewVerdict`                  | pass / retryable（带缺口反馈）/ blocked（need_info 问用户）/ fatal（边界违规）                                                                                                                        |
| `DocumentTemplate / SectionSpec` | 一次定义文档类型、章节顺序、职责、必需性和验收条件。Plan、拆解、执行与组装使用同一份定义                                                                                                              |
| `PlanContext`                    | 保存所选模板、草稿、澄清答案、假设和待确认项。分段执行可从 JSON 恢复上下文                                                                                                                            |

## 运行

前置：**在仓库根目录执行**（`python -m src.code.…` 依赖 cwd 下的 `src` 包）；真实模式需要 `.env` 模型配置；离线测试零凭据。产物统一写入 `outputs/plan_loop_agent/`（git-ignored），四段之间靠文件串联：`*_计划书.md` → `*_任务板.json` → `*_交付文档.md`。

**流式输出**：所有运行模式默认开启实时进度流（每行即时 flush）——每次模型请求（`⏳ 请求模型中`）、每轮 Plan（`▶ 第 N 轮`）、每个任务的选择与裁决（`▶ 选中 / ✓ 通过 / ↻ 重试 / ⛔ blocked`）逐行实时打印，长请求期间终端不再黑屏。代码内为可选回调：`run_plan_loop(..., progress=lambda m: print(m, flush=True))`，不传则安静（测试即静默路径）。

## 选择和自定义章节

从仓库根目录运行。显式选择文档类型时，每节都会经过单独的正文评审，程序核对条件 ID 和引用证据。

```powershell
python -m src.code.plan_loop_agent.demo --document-type multi_agent_workflow --ask "写一份产品、开发和测试 Agent 的研发协作方案"
python -m src.code.plan_loop_agent.demo --document-type meeting_plan --ask "设计一场 90 分钟用户访谈复盘会"
python -m src.code.plan_loop_agent.demo --document-type auto --ask "写一份分阶段迁移和回滚方案"
python -m src.code.plan_loop_agent.demo --template "roles=角色交接,gates=测试门禁,release=交付验收" --ask "写一份研发协作方案"
```

自动模式先展示模型推荐的章节，可确认、暂停或提供修改后的模板 JSON 文件。完整模板可通过 `--template-file` 传入，支持为每节设置 `purpose`、`required`、`minimum_done_when`、`target_done_when` 与字数区间，还可设定跨章节验收。API 可直接传入 `DocumentTemplate`，或使用 `document_type="auto"` 和 `template_confirm` 回调。

计划书 Markdown 同名 JSON 保存规划状态。用 `--stage split --plan-file` 读取计划，用 `--stage loop --board-file` 从原任务板恢复。计划待确认或请求中断时，可通过 `--stage plan --plan-file` 续写。整链路默认对必需槽位严格组装，`--allow-partial` 保留通过验收的内容并列出缺口。

## 五种测试方式

### ① 离线测试（不碰网络）

```bash
python -m pytest src/code/plan_loop_agent/tests -q
```

罐头 requester 覆盖：契约校验（问题卡上限/计划置换）、ask_user 两轮循环与假设收口、拆任务校验门（成环/槽位重复/组装任务/覆盖不足全部拒绝）、状态板 Loop（依赖选择、need_info blocked、验收裁决、失效下游）。改了逻辑先跑这个。

### ② `--stage plan`：只测 Plan 模式（ask_user → 计划书）

```bash
python -m src.code.plan_loop_agent.demo --stage plan
python -m src.code.plan_loop_agent.demo --stage plan --auto   # 自动取每题推荐答案（§2.8.4）
python -m src.code.plan_loop_agent.demo --stage plan --ask "你的需求原文"   # 换输入
```

交互规则：每轮最多 3 张问题卡，**输序号**选建议 / **打字**自定义 / **回车跳过**（按假设收口）。看什么：缺口提问质量（是否高影响、可回答）、`is_plan_completed` 判轮是否合理、假设清单。产出 `*_计划书.md`。

### ③ `--stage split`：只测 计划书 → 任务板

```bash
python -m src.code.plan_loop_agent.demo --stage split                     # 默认取最新计划书
python -m src.code.plan_loop_agent.demo --stage split --plan-file outputs/plan_loop_agent/xxx_计划书.md
```

看什么：拆解是否"只产出文档内容"（§3.3 十二条规则）、`done_when` 是否仅凭正文可检查、覆盖表（8 个部分各有哪个任务负责，缺失标 ⚠）、校验门（组装任务/槽位重复/成环直接拒绝）。产出 `*_任务板.json`（含状态，供阶段 3 消费）。

### ④ `--stage loop`：只测 状态板收敛 Loop

```bash
python -m src.code.plan_loop_agent.demo --stage loop                      # 默认取最新任务板
python -m src.code.plan_loop_agent.demo --stage loop --board-file outputs/plan_loop_agent/xxx_任务板.json
```

每轮打印"选了哪个任务 → pass/retryable/blocked/fatal → 已填槽位 N/8"。模型报 `need_info` 时**交互追问**（`--auto` 则按假设推进），用户回答后 blocked 任务回 `pending` 继续（§4.6/§4.8）。槽位填满后程序组装 `*_交付文档.md`；未填满则明说缺口。

### ⑤ `--stage pipeline`：整体 pipeline 一次跑通

```bash
python -m src.code.plan_loop_agent.demo --stage pipeline --auto   # 推荐：全自动
python -m src.code.plan_loop_agent.demo --stage pipeline          # 全交互
```

`run_plan_loop` 一体化入口：Plan 模式 → 拆任务 → 状态板 Loop → 组装，中途打印各阶段摘要与 Loop 轨迹，产出计划书与交付文档两份文件。用于端到端验收；分段测试用 ②③④ 定位问题。

## 设计要点

1. **每轮 ≤3 缺口（§2.2）**：用户注意力有限，缺口之间有依赖；跳过的问题按假设收口，不反复追问；
2. **重新判断而非问卷（§2.5）**：每轮带着新信息重新判断 `is_plan_completed`；轮数上限后剩余缺口全标假设；
3. **Plan 边界（§2.7）**：产出"行动规划"不是"行动"——任务板里没有"开会 / 接入 / 组装"任务（§3.6 校验门硬拒绝组装任务，外部动作词以警告清单返回）；
4. **验收两层（§4.5）**：程序查长度与边界措辞（"已完成 / 已接入"→ fatal，不论长短）；模型逐条对照 `done_when` 自检，未满足的以缺口反馈重试；
5. **失败回退（§4.8）**：单任务重试不影响其他槽位；`invalidate_downstream` 只失效依赖它的下游槽位；用户补充信息 → blocked 回 pending 继续 Loop；
6. **进度按槽位（§4.6）**：`已填槽位 N/M`，不按"跑了多少轮"；停滞（连续 N 轮无新槽位）与预算是独立停止条件。
