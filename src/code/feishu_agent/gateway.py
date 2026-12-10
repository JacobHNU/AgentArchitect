"""11 课：IM 网关——协议边界。Host 只认 IMGateway 协议，飞书细节封在 LarkGateway。

- `IMGateway`：send_text / send_card / update_card / create_document；
  测试与离线 demo 用 fakes.FakeGateway，不装飞书 SDK 也能跑全链路；
- `LarkGateway`：`lark-oapi` 的薄封装（惰性导入——未安装时报可执行的安装指引）。
  接口形状以 notebook 第四章为准；卡片更新 / 文档 block 写入的细节官方
  版本间有差异，出错时错误信息里带原始 msg，方便对照后台权限清单。
"""

from __future__ import annotations

import json
from typing import Any, Protocol

FEISHU_INSTALL_HINT = "未安装飞书 SDK：请先 `uv pip install lark-oapi`（或 pip install lark-oapi）"


class IMGateway(Protocol):
    def send_text(self, chat_id: str, text: str) -> str: ...
    def send_card(self, chat_id: str, card: dict) -> str: ...
    def update_card(self, message_id: str, card: dict) -> None: ...
    def create_document(self, title: str, markdown: str) -> tuple[str, str]: ...


class LarkGateway:
    """真实飞书网关。凭据从 .env 读：FEISHU_APP_ID / FEISHU_APP_SECRET。"""

    def __init__(self, app_id: str, app_secret: str):
        try:
            import lark_oapi as lark  # noqa: PLC0415
        except ImportError as exc:
            raise RuntimeError(FEISHU_INSTALL_HINT) from exc
        self._lark = lark
        self._app_id = app_id
        self._app_secret = app_secret
        self._client = (
            lark.Client.builder().app_id(app_id).app_secret(app_secret).build()
        )

    def fetch_tenant_access_token(self) -> str:
        """凭据实测：POST auth/v3/tenant_access_token/internal。

        code==0 说明 app_id / app_secret 正确且网络可达——这是发布前的
        最小连通性验证；token 本身只用于这次校验，不落盘不打印。
        """
        import httpx

        response = httpx.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": self._app_id, "app_secret": self._app_secret},
            timeout=15,
        )
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"feishu_credentials_rejected: code={payload.get('code')} msg={payload.get('msg')}"
            )
        token = payload.get("tenant_access_token") or ""
        if not token:
            raise RuntimeError("feishu_credentials_rejected: 未返回 tenant_access_token")
        return token

    # ---------------------------------------------------------------- 消息

    def send_text(self, chat_id: str, text: str) -> str:
        return self._send_message(chat_id, "text", {"text": text})

    def send_card(self, chat_id: str, card: dict) -> str:
        return self._send_message(chat_id, "interactive", card)

    def _send_message(self, chat_id: str, msg_type: str, content: Any) -> str:
        lark = self._lark
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        body = (
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type(msg_type)
            .content(
                content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            )
            .build()
        )
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(body)
            .build()
        )
        response = self._client.im.v1.message.create(request)
        if not response.success():
            raise RuntimeError(f"feishu_send_failed: {response.code} {response.msg}")
        data = response.data
        message_id = getattr(getattr(data, "message", None), "message_id", None) \
            or getattr(data, "message_id", None)
        if not message_id:
            raise RuntimeError(f"feishu_send_failed: 响应里没有 message_id: {data}")
        return message_id

    def update_card(self, message_id: str, card: dict) -> None:
        from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody

        request = (
            PatchMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                PatchMessageRequestBody.builder()
                .content(json.dumps(card, ensure_ascii=False))  # 本版本 builder 无 msg_type
                .build()
            )
            .build()
        )
        response = self._client.im.v1.message.patch(request)
        if not response.success():
            raise RuntimeError(f"feishu_update_failed: {response.code} {response.msg}")

    # ---------------------------------------------------------------- 文档

    @staticmethod
    def _markdown_blocks(markdown: str) -> list[dict]:
        """把 markdown 行映射成 docx 块（text/heading1-3/bullet/quote）。"""
        blocks: list[dict] = []

        def make(block_type: int, key: str, text: str) -> dict:
            text = text.replace("**", "")
            return {
                "block_type": block_type,
                key: {"elements": [{"text_run": {"content": text}}], "style": {}},
            }

        for raw in markdown.splitlines():
            line = raw.rstrip()
            if not line.strip():
                continue
            if line.startswith("### "):
                blocks.append(make(5, "heading3", line[4:]))
            elif line.startswith("## "):
                blocks.append(make(4, "heading2", line[3:]))
            elif line.startswith("# "):
                blocks.append(make(3, "heading1", line[2:]))
            elif line.startswith(("- ", "* ")):
                blocks.append(make(12, "bullet", line[2:]))
            elif line.startswith("> "):
                blocks.append(make(15, "quote", line[2:]))
            else:
                blocks.append(make(2, "text", line))
        return blocks

    def write_document_content(self, document_id: str, markdown: str) -> int:
        """把 markdown 写进文档正文（docx blocks API，httpx + tenant token）。

        返回写入的块数。docx 的页面块 block_id == document_id，顶层内容
        直接挂它下面；单次请求上限 50 块，分批写入。
        """
        import httpx

        blocks = self._markdown_blocks(markdown)
        token = self.fetch_tenant_access_token()
        headers = {"Authorization": f"Bearer {token}"}
        written = 0
        for start in range(0, len(blocks), 50):
            chunk = blocks[start:start + 50]
            response = httpx.post(
                f"https://open.feishu.cn/open-apis/docx/v1/documents/{document_id}"
                f"/blocks/{document_id}/children",
                headers=headers,
                json={"children": chunk, "index": -1},
                timeout=30,
            )
            payload = response.json()
            if payload.get("code") != 0:
                raise RuntimeError(
                    f"feishu_doc_content_failed: code={payload.get('code')} msg={payload.get('msg')}"
                )
            written += len(chunk)
        return written

    def create_document(self, title: str, markdown: str) -> tuple[str, str]:
        """创建飞书文档并写入 markdown 正文，返回 (document_id, url)。"""
        lark = self._lark
        from lark_oapi.api.docx.v1 import CreateDocumentRequest, CreateDocumentRequestBody

        request = (
            CreateDocumentRequest.builder()
            .request_body(
                CreateDocumentRequestBody.builder().title(title[:100]).folder_token("").build()
            )
            .build()
        )
        response = self._client.docx.v1.document.create(request)
        if not response.success():
            raise RuntimeError(f"feishu_doc_failed: {response.code} {response.msg}")
        document_id = response.data.document.document_id
        self.write_document_content(document_id, markdown)
        return document_id, f"https://feishu.cn/docx/{document_id}"
