"""11 课：常驻入口——飞书 WebSocket 长连接 → ImAgent。

    python -m src.code.feishu_agent.main

前置（notebook 第四章的开发者后台清单）：

1. 企业自建应用拿到 FEISHU_APP_ID / FEISHU_APP_SECRET（写入 .env）；
2. 开启机器人能力、订阅 im.message.receive_v1、选择长连接方式；
3. 权限：im:message、im:message:send_as_bot、im:chat:readonly（文档 P1 另加 docx:document）；
4. 发布版本并通过审核。

缺凭据时本模块打印配置清单并以非零码退出，不半启动。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from dotenv import load_dotenv

from .agent import ImAgent
from .gateway import LarkGateway
from .tools import workspace_root
from .workspace import TaskWorkspace


def find_env() -> str | None:
    from pathlib import Path

    for base in (Path.cwd(), *Path.cwd().parents):
        candidate = base / ".env"
        if candidate.exists():
            return str(candidate)
    return None


def require_feishu_creds() -> dict[str, str]:
    """读取飞书四件套。APP_ID/SECRET 必填；Encrypt Key 与 Verification Token
    在长连接模式下可选（后台配置了就填，未配置留空）。"""
    load_dotenv(find_env(), override=True)
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    encrypt_key = os.getenv("FEISHU_ENCRYPT_KEY", "").strip()
    verification_token = os.getenv("FEISHU_VERIFICATION_TOKEN", "").strip()
    if not app_id or not app_secret:
        print("缺少飞书凭据。请在 .env 设置（占位已就绪，填值即可）：")
        print("  FEISHU_APP_ID=cli_xxx")
        print("  FEISHU_APP_SECRET=xxx")
        print("  FEISHU_ENCRYPT_KEY=            # 长连接可选；后台配置了就填")
        print("  FEISHU_VERIFICATION_TOKEN=     # 长连接可选；后台配置了就填")
        print("并确认后台已开启机器人能力、订阅 im.message.receive_v1（长连接）、发布版本。")
        print("先跑凭据检查：python -m src.code.feishu_agent.feishu_check")
        print("没有飞书环境时先跑离线演示：python -m src.code.feishu_agent.demo")
        sys.exit(1)
    return {
        "app_id": app_id,
        "app_secret": app_secret,
        "encrypt_key": encrypt_key,
        "verification_token": verification_token,
    }


def build_agent() -> ImAgent:
    load_dotenv(find_env(), override=True)
    doc_enabled = os.getenv("FEISHU_DOC_ENABLED", "").strip().lower() in ("1", "true", "yes")
    app_id, app_secret = require_feishu_creds()
    gateway = LarkGateway(app_id, app_secret)
    workspace = TaskWorkspace(workspace_root())
    return ImAgent(gateway, workspace, doc_enabled=doc_enabled)


def extract_text(data: Any) -> tuple[str, str, str, str]:
    """P2ImMessageReceiveV1 → (tenant_id, chat_id, user_id, text)。防御式解析。"""
    event = getattr(data, "event", None)
    message = getattr(event, "message", None)
    sender = getattr(event, "sender", None)
    chat_id = getattr(message, "chat_id", "") or ""
    message_id = getattr(message, "message_id", "") or ""
    content_raw = getattr(message, "content", "") or "{}"
    user_id = ""
    sender_id = getattr(sender, "sender_id", None)
    user_id = getattr(sender_id, "open_id", "") or ""
    tenant_key = getattr(getattr(event, "header", None), "tenant_key", "") or ""
    thread_id = getattr(message, "root_id", "") or ""   # 话题消息的 root_id 作为 thread
    try:
        content = json.loads(content_raw)
    except json.JSONDecodeError:
        content = {}
    text = str(content.get("text") or "").strip()
    return tenant_key, chat_id, user_id, f"{text}\x00{message_id}\x00{thread_id}"


def main() -> None:
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

    creds = require_feishu_creds()

    # 启动前凭据实测：拿不到 tenant_access_token 就别起长连接
    gateway = LarkGateway(creds["app_id"], creds["app_secret"])
    try:
        gateway.fetch_tenant_access_token()
        print("[feishu_agent] 凭据验证通过（tenant_access_token 获取成功）")
    except Exception as exc:
        print(f"[feishu_agent] 凭据验证失败：{exc}")
        print("→ 检查 .env 的 FEISHU_APP_ID / FEISHU_APP_SECRET，或先跑：")
        print("  python -m src.code.feishu_agent.feishu_check")
        sys.exit(1)

    doc_enabled = os.getenv("FEISHU_DOC_ENABLED", "").strip().lower() in ("1", "true", "yes")
    agent = ImAgent(gateway, TaskWorkspace(workspace_root()), doc_enabled=doc_enabled)
    seen_message_ids: set[str] = set()

    def on_message(data: P2ImMessageReceiveV1) -> None:
        tenant_key, chat_id, user_id, packed = extract_text(data)
        parts = packed.split("\x00")
        if len(parts) < 2:
            return
        text, message_id = parts[0], parts[1]
        thread_id = parts[2] if len(parts) > 2 and parts[2] else None
        if not text or not chat_id or message_id in seen_message_ids:
            return  # 去重：飞书事件可能重推
        seen_message_ids.add(message_id)
        print(f"[feishu_agent] 收到消息 chat={chat_id} user={user_id}: {text[:60]}", flush=True)
        coro = agent.handle_message(tenant_key, chat_id, user_id, text, thread_id=thread_id)

        # 飞书 SDK 在它自己的事件循环线程里分发事件：有运行中的 loop 就把协程
        # 调度到那个 loop（asyncio.run 在此处会抛"running event loop"）；
        # 万一落在普通线程，再退回 asyncio.run。两条路都把异常打成日志。
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            task = loop.create_task(coro)

            def _done(task: asyncio.Task) -> None:
                if task.cancelled():
                    return
                exc = task.exception()
                if exc is not None:
                    print(f"[feishu_agent] 本轮失败: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
                else:
                    outcome = task.result()
                    print(f"[feishu_agent] 本轮完成: status={outcome['status']} "
                          f"tools={outcome['tools_called']} {outcome['duration_ms']}ms", flush=True)

            task.add_done_callback(_done)
        else:
            try:
                outcome = asyncio.run(coro)
            except Exception as exc:
                print(f"[feishu_agent] 本轮失败: {type(exc).__name__}: {exc}", flush=True)
                return
            print(f"[feishu_agent] 本轮完成: status={outcome['status']} "
                  f"tools={outcome['tools_called']} {outcome['duration_ms']}ms", flush=True)

    handler = (
        lark.EventDispatcherHandler.builder(
            creds["encrypt_key"], creds["verification_token"]
        )  # 长连接模式下两项可选：后台配置了就传，未配置传空串
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    ws = lark.ws.Client(
        creds["app_id"],
        creds["app_secret"],
        event_handler=handler,
        log_level=lark.LogLevel.INFO,
        auto_reconnect=True,   # 断线自动重连（SDK 内置；notebook 待补充项之一）
    )
    print("[feishu_agent] 长连接启动，等待消息…（Ctrl+C 退出；SDK 已开启 auto_reconnect）")
    attempt, max_attempts = 1, 5
    import time

    while attempt <= max_attempts:
        try:
            ws.start()  # 常驻阻塞；异常退出（网络抖动等）按指数退避重启
        except KeyboardInterrupt:
            print("[feishu_agent] 收到退出信号，再见")
            return
        except Exception as exc:
            wait = min(60, 2 ** attempt)
            print(f"[feishu_agent] 连接异常退出（{type(exc).__name__}: {str(exc)[:120]}），"
                  f"{wait}s 后第 {attempt}/{max_attempts} 次重启")
            attempt += 1
            time.sleep(wait)
    print("[feishu_agent] 多次重启失败，退出。请检查网络后重试。")
    sys.exit(1)


if __name__ == "__main__":
    main()
