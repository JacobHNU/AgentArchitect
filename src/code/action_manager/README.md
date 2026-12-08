# 07 Action Manager：注册、信息读取与调用

## 目的

把普通 Python 函数纳入统一 action 目录，解决工具不再固定后的三个问题：

- 说明书散落：统一生成模型可见的工具说明；
- 调用入口不统一：统一校验、执行和错误收敛；
- 能力不可发现：按名称读取单个或一组工具。

最小数据模型只有四项：`name / description / args / func`。

## 功能

- `register(func, name=None, description=None, args=None)`：显式注册；
- `@manager.register`：装饰器注册，返回原函数；
- 归一规则：name 默认函数名，description 默认 docstring，args 默认从签名推导；
- 注册校验：重名拒绝、缺少描述拒绝、显式 args 与函数参数不一致拒绝；
- `get(name) / get_many(names)`：按名称读取 `ActionSpec`；
- `get_infos(names)`：从全局目录投影模型视图（`name / description / parameters`），不暴露 `func`；
- `call(name, arguments)`：按名称调用；名称不存在抛 `KeyError`，参数缺失/多传抛 `TypeError`，成功返回 `Observation`，函数异常返回 `Observation(ok=False)`。

## 结构

```text
src/code/action_manager/
├── manager.py        # ActionSpec + ActionManager + build_args_model
├── example.py        # 完整业务样例：search / browse / summarize + 两组名称清单
├── README.md
└── tests/
    └── test_manager.py
```

## 使用

```python
from src.code.action_manager.manager import ActionManager

manager = ActionManager()

@manager.register
async def search(query: str, limit: int = 5) -> dict:
    """搜索最近 N 天的科技新闻。"""
    return {"query": query, "limit": limit}

RESEARCH_TOOL_NAMES = ["search"]
tools = manager.get_infos(RESEARCH_TOOL_NAMES)   # 注入 Prompt
observation = await manager.call("search", {"query": "openai"})
```

读取行为：

- `get_infos("search")` 与 `get_infos(["search"])` 都返回列表；
- 一组名称按请求顺序返回；
- 未注册名称抛 `KeyError`；
- 模型视图不包含 `func`。

### 动态装载

同一个 manager 可以被多个调用方共享，调用方在运行时传入不同名称清单：

| 调用方         | 运行时传入                  | 得到的说明  |
| -------------- | --------------------------- | ----------- |
| 研究 agent     | `["search", "browse"]`    | 搜索 + 读取 |
| 写作 agent     | `["browse", "summarize"]` | 读取 + 总结 |
| 固定工作流步骤 | `["browse"]`              | 只读取      |

动态装载不意味着 manager 要理解用户语义：它不接收用户问题，不做意图识别、任务分类、召回排序。名称清单由外层 agent 代码、工作流配置或任务编排层产生，manager 只做“名称 → 模型视图”的投影。

### 调用行为

| 情况            | 行为                                                     |
| --------------- | -------------------------------------------------------- |
| 名称不存在      | 立即抛`KeyError`，不寻找相似工具                       |
| 参数缺失 / 多传 | 用函数签名`bind` 检查，立即抛 `TypeError`            |
| 正常执行        | 返回`Observation(ok=True, data=...)`                   |
| 函数内部异常    | 返回`Observation(ok=False, error="action_error: ...")` |

manager 不总结结果，也不决定 ReAct 的下一步。

运行完整样例：

```powershell
.\.venv\Scripts\python.exe -m src.code.action_manager.example
```

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest src\code\action_manager\tests -q
```

当前 19 个测试通过。

## 设计边界

- 模型只看到说明和参数，看不到 `func`；
- agent 只保存一组名称，不复制 schema、不持有实现；
- 名称不存在、参数缺失/多传直接抛错，不寻找相似工具；
- 函数内部异常返回 `Observation(ok=False)`，交给 06 的循环；
- 本课不处理召回、权限、版本、超时、审批；这些是 7.8 的后续问题。

## 09 课在其上的扩展

09 课（MCP 接入）把远程 MCP 工具也 `register` 进同一个 `ActionManager`，为此在 `manager.py` 上补了向后兼容的能力，四项核心与上述行为不变、19 个测试不改：

- `register(..., schema=..., source=..., server=..., read_only=..., replace=True)`：远程工具的参数格式用 Server 原样的 JSON Schema；`replace` 用于刷新时替换同名定义；
- 可用性：`mark_unavailable` / `mark_server_unavailable` / `mark_server_available` / `servers()` / `write_names()` / `names(available_only=, server=)`；
- `call`：不可用的 action 返回 `tool_unavailable`；func 直接返回 `Observation` 时原样透传。

说明见 `src/code/mcp_agent/README.md`，测试见 `src/code/mcp_agent/tests/test_manager_remote.py`。
