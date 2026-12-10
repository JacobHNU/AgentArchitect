"""第 11 课第四章实测：飞书凭据与长连接前置检查（逐步检查器）。

    python -m src.code.feishu_agent.feishu_check

检查步骤：
  1. .env 四件套（APP_ID / APP_SECRET 必填；ENCRYPT_KEY / VERIFICATION_TOKEN 长连接可选）；
  2. 真实请求 tenant_access_token——凭据正确且网络可达的最小证明；
  3. 给出长连接真跑与联调的操作指引（发一条消息给机器人即触发整条链路）。

前置（飞书开放平台 https://open.feishu.cn ）：
  创建企业自建应用 → 开机器人能力 → 事件订阅 im.message.receive_v1（选长连接）
  → 权限 im:message、im:message:send_as_bot、im:chat:readonly → 发布版本并通过审核。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from src.code.feishu_agent.gateway import LarkGateway


def find_env() -> Path | None:
    for base in (Path.cwd(), *Path.cwd().parents):
        candidate = base / ".env"
        if candidate.exists():
            return candidate
    return None


def step(title: str) -> None:
    print(f"\n── {title}")


def main() -> int:
    step("步骤 1 / 3：检查 .env 四件套")
    load_dotenv(find_env(), override=True)
    entries = {
        "FEISHU_APP_ID": os.getenv("FEISHU_APP_ID", "").strip(),
        "FEISHU_APP_SECRET": os.getenv("FEISHU_APP_SECRET", "").strip(),
        "FEISHU_ENCRYPT_KEY": os.getenv("FEISHU_ENCRYPT_KEY", "").strip(),
        "FEISHU_VERIFICATION_TOKEN": os.getenv("FEISHU_VERIFICATION_TOKEN", "").strip(),
    }
    missing_required = [k for k in ("FEISHU_APP_ID", "FEISHU_APP_SECRET") if not entries[k]]
    for name, value in entries.items():
        state = "已配置（值不打印）" if value else "未填"
        print(f"  - {name}: {state}")
    if missing_required:
        print(f"\n  ✗ 必填项缺失：{missing_required}")
        print("  → 在 .env 里填入开放平台『凭证与基础信息』页的 App ID / App Secret，然后重跑本命令。")
        print("  → Encrypt Key / Verification Token 是『事件订阅』页的值，长连接模式下可留空。")
        return 1
    print("  ✓ 必填项齐全；Encrypt/Verification 长连接可选"
          + ("（两项均已填）" if entries["FEISHU_ENCRYPT_KEY"] and entries["FEISHU_VERIFICATION_TOKEN"] else ""))

    step("步骤 2 / 3：真实请求 tenant_access_token（凭据 + 网络最小证明）")
    gateway = LarkGateway(entries["FEISHU_APP_ID"], entries["FEISHU_APP_SECRET"])
    try:
        gateway.fetch_tenant_access_token()
        print("  ✓ code=0，凭据有效（token 不打印、不落盘）")
    except Exception as exc:
        print(f"  ✗ {exc}")
        print("  → 核对 App ID / App Secret 是否来自同一应用；应用是否已发布；本机能否访问 open.feishu.cn。")
        return 1

    step("步骤 3 / 3：长连接真跑与联调指引")
    print("  ✓ 前置全部就绪。接下来：")
    print("    1) python -m src.code.feishu_agent.main   # 启动长连接（auto_reconnect 已开启）")
    print("    2) 在飞书里私聊机器人（或群里 @机器人）发一句：")
    print("       下个月找个周末，杭州周边，12 个人，预算 5000，别爬山")
    print("    3) 观察卡片流式回显：进行中 → 需要补充信息 →（补充后）方案卡")
    print("    4) 会话文件在 outputs/feishu_sessions/ 下按会话 key 分目录")
    return 0


if __name__ == "__main__":
    sys.exit(main())
