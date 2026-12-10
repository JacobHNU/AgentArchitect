# feishu_agent（11 课：接入 IM 的团建规划 Agent）

把前 10 课的零件装成"用户能用"的产品：飞书消息触发 → 多轮澄清 → 高德地图 MCP →
卡片流式回显 → `data.json` / `meta.json` 会话存储。模块边界对应 notebook 第二章架构图：

| 文件 | 职责 | 不负责 |
| --- | --- | --- |
| `contracts.py` | `SessionData`（data.json，存事实）/ `SessionMeta`（meta.json，存元信息）/ `WorkspaceUpdate` | 业务判断 |
| `workspace.py` | 会话 key（支持群聊话题 thread）→ 隔离目录；原子写；损坏降级；TTL 清理 `prune_expired` | 卡片、模型 |
| `projection.py` | 把 SessionData 投影成紧凑上下文块（已知事实 / 待确认 / 问过的问题 / 证据） | 存取 |
| `events.py` | 步骤流事件（10 类）+ `ProgressReporter`（节流/降级）+ `TraceSink`（事件落盘 trace.jsonl，§8.2 trace 维度） | 飞书协议 |
| `cards.py` | 纯函数渲染：进度 / 最终 / 澄清 / 错误四类卡片 JSON | 发送 |
| `gateway.py` | `IMGateway` 协议 + `LarkGateway`（lark-oapi 薄封装，惰性导入） | 业务 |
| `loop.py` | 收敛层：澄清暂停 + **每会话追问上限（验收标准 2 的最多 2 轮）**、重复签名拒绝、外部工具次数上限、**连续失败阈值**、步数 / 墙钟预算、步骤事件 | 提示词 |
| `model.py` | `SessionModel`：palette + 投影上下文 → 一个 JSON 决定（action / final / clarify） | 工具执行 |
| `tools.py` | `build_manager`（workspace.read / workspace.write 本地 action）+ `mount amap`（09 课 adapter 模式） | 会话隔离 |
| `agent.py` | `ImAgent`：一轮 turn 的编排（读会话 → 投影 → 循环 → 原子写回 → 回显 → **audit.jsonl 审计 + trace.jsonl 事件链**：run_id 贯穿，工具级耗时可回放） | 具体能力 |
| `main.py` | 飞书 WebSocket 长连接常驻入口（消息去重、事件解析） | 离线演示 |
| `demo.py` | 离线端到端：FakeGateway + 离线假高德 + 脚本化模型，三轮走完 P0 全流程 | — |
| `fakes.py` | `FakeGateway`（可编程限流失败）、离线假高德（杭州罐头数据） | — |

与 notebook 概念的对应：`mount amap` 就是 `use_mcp` 的实现位——先发现（tools/list）
再注册（ActionManager），不决定模型用不用；文件沙盒（TaskWorkspace）不是第 10 课的
代码沙盒，代码沙盒默认不挂载。

## 运行

```bash
# 离线演示（不需要飞书 / 高德 / 模型凭据）
python -m src.code.feishu_agent.demo

# 接入真实飞书 + 真实高德（.env 占位已就绪，填值即可；先跑 feishu_check 验证）：
#   FEISHU_APP_ID=cli_xxx              # 凭证与基础信息页
#   FEISHU_APP_SECRET=xxx
#   FEISHU_ENCRYPT_KEY=                # 事件订阅页；长连接模式下可选
#   FEISHU_VERIFICATION_TOKEN=         # 同上，可留空
#   FEISHU_DOC_ENABLED=1               # 可选：最终方案写飞书文档
#   AMAP_MAPS_API_KEY=xxx              # 不配则挂离线假高德（demo 数据）
python -m src.code.feishu_agent.feishu_check   # 凭据检查：四件套 + tenant_access_token 实测
#   AMAP_MCP_COMMAND=["npx","-y","@amap/amap-maps-mcp-server"]   # 可选覆盖
python -m src.code.feishu_agent.main
```

模型配置沿用 06 课的 `.env` 入口：`AGENT_PROVIDER` → `{PROVIDER}_API_KEY/_BASE_URL/_MODEL`。

## 测试

```bash
python -m pytest src/code/feishu_agent/tests   # 31 个离线测试
```

与 09 课相同的原因（各课 tests 目录下有同名测试文件，如 `test_agent.py`），
本课套件请**单独运行**；回归其它课请分开执行：

```bash
python -m pytest src/code/research_agent/tests src/code/mcp_agent/tests src/code/action_manager/tests
```

覆盖：路径穿越与 Windows 目录名（key 里的 `:` 落盘时转 `_`）、原子写与损坏降级、
投影防重复追问、澄清暂停、重复签名拒绝、工具次数上限（本地 workspace 工具豁免）、
步数 / 预算 / 收敛卡死、卡片节流与降级、三轮端到端 + 会话隔离、失败轮的部分方案兜底。

## 已知边界（对应 notebook 附录的待补充清单）

- 飞书卡片 JSON 用官方基础模板字段，复杂组件与消息更新限流参数需联调时校准；
- 文档正文已实现 v1（markdown 行 → text/heading/bullet/quote 块，经 docx blocks API）；代码块/表格/图片未做；
- 心跳与优雅退出未做（SDK 已开启 auto_reconnect，main 启动前实测凭据、异常退出按指数退避重启 5 次）；卡片更新失败的原因会打进 bot 日志（[cards] 前缀）；
- `lark-oapi` 接口名随版本可能变化，报错信息带原始 `code/msg` 便于对照。

## 可观测性（§8.2 对照）

»Ự¸ùĿ¼£ºG:6
December\AgentArchitect\outputseishu_sessions
{
  "sessions": 3,
  "sessions_with_final": 3,
  "turns": 10,
  "final": 7,
  "clarify_paused": 1,
  "failed": 2,
  "success_rate_turn": 0.7,
  "success_rate_session": 1.0,
  "avg_steps": null,
  "avg_duration_ms": 77797,
  "tool_calls": {},
  "tool_failures": {}
}

| 维度 | 实现 |
| --- | --- |
| trace | 会话目录 `trace.jsonl`：一次 turn 的 10 类事件逐条落盘，`run_id` 贯穿 audit 与 trace，可整链回放 |
| 工具级追踪 | `tool_finished` 事件带单次调用耗时与错误（trace.jsonl） |
| 审计 | `audit.jsonl`：ts / user / turn / status / steps / tools / duration_ms / error / run_id |
| 指标 | `metrics.collect(root)`（纯函数，供测试）+ 上面 CLI；成功率分轮级与会话级 |
| 成本 | v1 只记墙钟耗时；token/费用计量待 Agently 透出 usage 后补充 |

## 与 notebook 验收标准（v1）的对应

| 验收标准 | 落点 | 测试 |
| --- | --- | --- |
| 1 发一句话能回复并开始规划 | `ImAgent.handle_message` + 进度卡 | `test_agent` 三轮流程 |
| 2 最多追问 2 轮、不重复问 | `ConvergenceConfig.max_clarifications` + `data.asked_questions` 投影 | `test_clarify_cap_forces_partial_answer` / `test_clarify_within_cap_still_pauses` |
| 3 至少调用一次高德 MCP 且卡片显示进度 | 假/真 amap 挂载 + `ProgressReporter` | `test_three_turn_flow_with_isolation` |
| 4 最终输出含行程 / 交通 / 天气 / 预算 | §7 prompt 约定 + `final_card` | 脚本化模型的 final 文本 |
| 5 同群不同用户互不干扰 | 会话 key（tenant:chat:user[:thread]）→ 目录隔离 | `test_audit_recovery_and_thread_isolation` |
| P1 会话持久化 / 文档 / 审计 | `data.json`+`meta.json` 跨实例恢复 / `FEISHU_DOC_ENABLED` + `create_document` / `audit.jsonl` | `test_audit_recovery_and_thread_isolation` |
| 进程重启恢复 | `workspace.load` 按 key 从磁盘还原 turn 与事实 | 同上（新实例 turn=2） |
| TTL 清理 | `TaskWorkspace.prune_expired(max_age_days)` | `test_prune_expired_removes_old_sessions` |
