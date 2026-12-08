"""09 课：一条命令跑通全部演示。

运行：

    python -m src.code.mcp_agent.main

依次执行：

1. client_demo：两个 stdio Server → 适配 → 注册进 ActionManager → 统一调用 → 错误分层 → 失效；
2. agent_demo：本地 + 远程在同一个 ActionManager 里，接进 06 的 ReAct 回路 + 远程写工具审批 + Server 下线。
"""

from __future__ import annotations

from . import agent_demo, client_demo


def main() -> None:
    print("#" * 60)
    print("# 第一部分：Host 侧整合联调（client_demo）")
    print("#" * 60)
    client_demo.main()

    print("\n\n")
    print("#" * 60)
    print("# 第二部分：同一个 ActionManager + ReAct 回路（agent_demo）")
    print("#" * 60)
    agent_demo.main()


if __name__ == "__main__":
    main()
