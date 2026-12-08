# 09 把 MCP 工具接回 agent 的行动能力：适配、同步进 ActionManager、调用桥与联调

## 目的

08 课让 Client 能调通 Server；本课让 Host 把远程工具接回 06 的 ReAct 回路和 07 的 ActionManager：

- **适配**：`tools/list` 的每一项对齐成 07 的 `ActionSpec`（`name / description / args / func`）；
- **登记**：远程工具 `register` 进 `ActionManager`，与本地 action 同在一个目录，处理命名空间、冲突、刷新与失效；
- **调用**：本地与远程走同一个 `manager.call`，远程的 `content / isError` 收敛为 06 课的 `Observation`，错误分四层；
- **治理**：模型只看 palette（一组名称），权限过滤在召回之前；远程写工具复用审批暂停，输出按不可信数据处理。

能力目录只有一个：07 的 `ActionManager`。本模块不另建目录。

## ActionManager 为此补了什么

07 的四项核心（`name / description / args / func`）和原有行为不变，19 个测试不改；
`manager.py` 上增加了三项向后兼容的能力，测试在 `mcp_agent/tests/test_manager_remote.py`：

| 能力 | 用法 | 为什么需要 |
| --- | --- | --- |
| 注册远程工具 | `register(func, name=..., description=..., schema=input_schema, source="mcp", server=..., read_only=...)` | 远程工具的参数格式是 Server 原样的 JSON Schema，不推导 pydantic 模型 |
| 替换同名定义 | `register(..., replace=True)` | 刷新时定义可能变化（`replace` 是 07 笔记里预留的设计点） |
| 可用性 | `mark_unavailable` / `mark_available` / `mark_server_unavailable` / `mark_server_available` / `servers()` / `write_names()` / `names(available_only=, server=)` | Server 下线、工具被移除是运行时状态 |
| 调用 | `call` 对不可用的 action 返回 `tool_unavailable`；func 直接返回 `Observation` 时原样透传 | 远程调用桥已经把结果收敛成 `Observation` |

## 功能

| 文件 | 职责 |
| --- | --- |
| `adapter.py` | `MCPToolAdapter`：`load()` / `adapt(tool)` → 07 的 `ActionSpec`；名称加 `{server}.{tool}`，描述与 inputSchema 原样保留，`func` 由 bridge 生成 |
| `sync.py` | `register_server` / `refresh_server`：拉 `tools/list` → 适配 → 冲突检查 → `manager.register`，产出差异报告；`palette_names` 生成挂载给模型的名称清单；`ManagerDispatcher` 把 ActionManager 接进 06 的 `run_loop` |
| `bridge.py` | `call_remote`：应用校验（JSON Schema）→ `client.call_tool(raise_on_error=False)` → 四层错误映射；`make_remote_func` 生成远程 `func`；`suspects_instruction` 启发式告警 |
| `fakes.py` | 离线 fake client：E1–E4 不需要真实 Server |
| `server.py` | fastmcp Server：技术情报资料库（`search_news` / `browse` / `save_report` 三个 Tool；另声明 Resource `reports://daily/{date}` 与 Prompt `weekly_digest`，三类原语补齐） |
| `http_server.py` | 同一能力库的 Streamable HTTP 部署：`StaticTokenVerifier` Bearer 鉴权 + 工具内 scope 校验 + `executed_as` 审计 + `/healthz` 健康检查（8.5 ①②） |
| `runtime_governance.py` | 运行期治理 Server：进度上报（`ctx.report_progress`）、慢速工具（取消演示）、运行期新增工具并显式发 `tools/list_changed` 通知 |
| `http_demo.py` | 拉起 HTTP Server → 健康检查 → 鉴权三态（无令牌 / 只读 / 读写）→ 注册进 ActionManager |
| `notes_server.py` | fastmcp Server：研究笔记库（`search_notes` / `add_note`） |
| `client_demo.py` | 两个 stdio Server → 适配 → 注册进 ActionManager → 统一调用 → 四层错误 → 失效 |
| `agent_demo.py` | 本地 + 远程在同一个 ActionManager 里，接进 06 的 ReAct 回路：远程读 → 本地整理 → 远程写（审批暂停 / 恢复 / 拒绝）→ Server 下线 |
| `main.py` | 依次运行两个 demo |

## 四层错误

| 层 | 例子 | `Observation` |
| --- | --- | --- |
| application | 参数不符合 Server 的 inputSchema | `error="invalid_arguments: …"`，请求不发出 |
| transport | 连接断开、进程退出、超时 | `error="transport_error: …"`，`retryable=True`；该 Server 的工具标记不可用 |
| jsonrpc | 响应里的 error 字段（如未知工具） | `error="protocol_error: …"` |
| tool | 正常响应且 `isError` 为 true | `error="tool_error: …"`，交给循环处理 |

Server 被标记不可用后，调用它的任何工具都返回 `tool_unavailable: …`（`layer="availability"`），
直到 `refresh_server` 成功；刷新时每个工具都重新绑定到本次连接。

## 使用

在项目根目录运行：

```bash
python -m src.code.mcp_agent.main
```

在代码里复用：

```python
from src.code.action_manager.manager import ActionManager
from src.code.mcp_agent.adapter import MCPToolAdapter
from src.code.mcp_agent.client_demo import SERVER_FILE, make_client
from src.code.mcp_agent.sync import ManagerDispatcher, palette_names, register_server
from src.code.research_agent.approval import ApprovalPolicy
from src.code.research_agent.loop import run_loop

manager = ActionManager()                          # 唯一的目录；本地函数用 @manager.register 注册
async with make_client(SERVER_FILE) as client:
    await client.initialize()
    await register_server(manager, MCPToolAdapter("technews", client))
    palette = palette_names(manager, allowed={"technews.search_news"})   # 挂给模型的工具（名称清单）
    approval = ApprovalPolicy(required_tools=manager.write_names())      # 远程写工具需要审批
    state = await run_loop(goal, model, ManagerDispatcher(manager), approval=approval)
```

## 测试

```bash
python -m pytest src/code/mcp_agent/tests -q
```

HTTP 鉴权演示（另需终端运行）：

```bash
python -m src.code.mcp_agent.http_demo
```

当前 73 个测试通过：ActionManager 扩展 17 + 适配 10 + 调用桥 11 + 同步 15 + 混合回路 3 + stdio 联调 5 + 原语声明与读取 2 + HTTP 鉴权 6 + 运行期治理 4。
07 原有的 19 个测试不改，仍然通过。

> 06 与 08 的测试目录都有 `test_loop.py` 且都不是包，pytest 同一次运行同时收集这两个目录会报 “import file mismatch”；分开运行即可，本模块的测试文件名不与其他模块重复。

## 设计边界

- 远程工具的 `args` 保留 Server 的 `inputSchema`，不转成 pydantic 模型再生成，避免丢字段、丢约束；Host 侧校验用 JSON Schema 完成；
- `annotations` 未声明时按写工具对待（规范默认 `readOnlyHint=false`）；注解只决定默认是否自动放行，不作为可信事实；
- 未知名称、名称冲突、重复登记直接报错（与 07 的 fail-fast 一致）；Server 下线、工具被移除是运行时状态，收敛为失败的 `Observation`；
- 不做相似工具回退、不做自动重试：重试与换工具是 06 循环的策略，不是目录的职责；
- 工具输出只进 `Observation.data`，`untrusted=True`；`injection_suspected` 只是告警线索，不是安全证明；
- 命名空间分隔符用 `.`；若模型供应商限制 function name 字符，在给模型看的边界做映射；
- 传输：stdio 与 Streamable HTTP 都已实现（HTTP 带 Bearer 鉴权与健康检查）；OAuth 2.1 完整授权流程与沙箱运行留作生产化改造（E8 检查清单兜底）；
- `list_changed`：fastmcp 4.2.7 的 `add_tool` 不会自动发通知——运行期新增工具须在请求内显式 `ctx.send_notification(...)`，客户端用 `message_handler.on_tool_list_changed` 接收（legacy 模式）；
- 进度上报：服务端 `ctx.report_progress` 需客户端传 progress_handler 才生效；请求取消 = 取消 Task / CancelScope / 超时，底层自动发 notifications/cancelled 且会话存活；
