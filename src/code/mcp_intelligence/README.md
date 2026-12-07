# 08 MCP 最小联调：fastmcp Server / Client 与 Observation 映射

## 目的

用一条命令跑通 8.4 的最小流程：Client 把 Server 拉成 stdio 子进程，
完成 `initialize → tools/list → tools/call` 闭环，并把协议结果映射成
06 课的 `Observation`。数据写死、不联网、不依赖 LLM。

三个源文件对应 8.1 的三个角色：

- `server.py`：能力提供方，模拟另一个团队独立交付（不 import 仓库其他模块）；
- `client.py`：协议连接器，只负责拉起子进程、握手、发现、调用；
- `mapping.py`：Host 映射，把协议结果收敛为应用层的 `Observation`。

## 功能

- Server 声明两个 Tool：`search_news(query, days=7)`、`browse(url)`；
  `browse` 对非 http(s) 地址抛 `ValueError`，fastmcp 转成 `ToolError`，
  用来演示工具执行层失败；
- Client 用 `StdioTransport(command=sys.executable, keep_alive=False)`
  拉起子进程；`mode="legacy"` + `auto_initialize=False` 让 initialize
  显式发生（fastmcp 4.x 默认 `mode="auto"` 会跳过握手）；
- `call_tool(name, arguments, known_tools)`：名称必须来自上一步发现，
  未知名立即 `KeyError`；`ToolError` 收敛为 `Observation(ok=False)`；
- 映射保持 07 的契约：`tools/list` → 模型视图，`tools/call` → `Observation`。

## 结构

```text
src/code/mcp_intelligence/
├── server.py        # FastMCP 实例 + 两个工具（独立进程，固定数据）
├── client.py        # stdio 连接 + initialize / list / call 三步
├── mapping.py       # 协议结果 → Observation（纯函数）
├── main.py          # 联调入口：打印整个闭环
├── README.md
└── tests/
    ├── test_server.py    # 进程内连接：声明、schema、成功、失败
    ├── test_mapping.py   # 映射纯函数
    └── test_loop.py      # stdio 真子进程端到端
```

## 使用

在项目根目录运行：

```bash
python -m src.code.mcp_intelligence.main
```

也可以在 `src/code/` 目录下直接运行（模块内对 `Observation` 的导入做了双路径回退）：

```bash
python -m mcp_intelligence.main
```

输出四段：`initialize`（协议版本 + Server 名）、`tools/list`（工具清单）、
一次成功调用、一次失败调用，全部收敛为 `Observation`。

在代码里复用（09 课 Host 接入的基础）：

```python
from src.code.mcp_intelligence.client import (
    call_tool, initialize, list_tool_infos, make_client,
)

async with make_client() as client:
    info = await initialize(client)
    infos = await list_tool_infos(client)
    names = [item["name"] for item in infos]
    observation = await call_tool(client, "search_news", {"query": "openai"}, names)
```

## 测试

```bash
python -m pytest src/code/mcp_intelligence/tests -q
```

当前 10 个测试通过（进程内 4 + 映射 3 + stdio 端到端 3）。

## 设计边界

- 第一版只声明 Tools；Resources / Prompts 不在范围（8.3 有概念对照）；
- 传输只用 stdio；Streamable HTTP、鉴权、超时重连留到后续课程；
- `browse` 的失败是“工具执行结果”，收敛为 Observation；
  未知工具名是“调用方配置错误”，直接 KeyError，不混进执行结果；
- stdio Server 由 Client 按需拉起：手动运行 `server.py` 会一直等待 stdin，
  属于正常现象；
- 模块名 `mcp_intelligence` 对应课程故事线“技术情报资料库”。
