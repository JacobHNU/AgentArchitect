"""09 课：把 MCP 工具接回 agent 的行动能力——适配、同步进 ActionManager、调用映射与联调。

模块结构与课程小节的对应：

- `adapter.py`     9.2 远程工具适配：tools/list → 07 的 ActionSpec（name / description / args / func）
- `sync.py`        9.3 登记、命名空间与刷新；9.5 挂载视图（palette）；把 ActionManager 接进 06 的循环
- `bridge.py`      9.4 调用与结果映射：content / isError → Observation，错误分四层
- `fakes.py`       离线 fake client：E1–E4 不需要真实 Server
- `server.py`      fastmcp Server：技术情报资料库（另一个团队交付）
- `notes_server.py` fastmcp Server：研究笔记库（第二个团队交付）
- `client_demo.py` E5：真实 stdio 联调 + E3 / E7 的错误与失效演示
- `agent_demo.py`  E4 / E6：本地 + 远程在同一个 ActionManager，接进 06 的 ReAct 回路，远程写工具审批
- `main.py`        一条命令跑通全部演示

能力目录只有一个：07 的 `ActionManager`。本模块不另建目录。
"""

from .adapter import MCPToolAdapter
from .bridge import call_remote, validate_arguments
from .sync import ManagerDispatcher, RefreshReport, palette_names, refresh_server, register_server

__all__ = [
    "ManagerDispatcher",
    "MCPToolAdapter",
    "RefreshReport",
    "call_remote",
    "palette_names",
    "refresh_server",
    "register_server",
    "validate_arguments",
]
