"""09 课：技术情报资料库 HTTP Server——Streamable HTTP + 鉴权透传（8.5 ①②的落地）。

与 stdio 版（server.py）提供同样的三个工具，差异在部署与治理：

- 传输：`mcp.run(transport="http", ...)`——MCP 端点 http://127.0.0.1:<port>/mcp；
- 鉴权：`StaticTokenVerifier` 校验 Bearer 令牌（开发/测试形态；生产换 JWTVerifier + OAuth）；
  令牌 claims 里的 client_id 就是“真实调用者身份”，随请求透传到工具；
- 授权：`require_scopes` 按工具要求 scope——读工具要 technews.read，
  写工具 save_report 要 technews.write（8.5.2 的“最小权限”）；
- 审计：save_report 把“谁执行的”（executed_as）写进返回结果；
- 健康检查：`@mcp.custom_route("/healthz")`——8.5.1 的健康检查端点。

令牌是写死的静态表（StaticTokenVerifier 仅限开发/测试）；生产用标准 JWT + OAuth 2.1。

运行：python -m src.code.mcp_agent.http_server --port 8899
"""

from __future__ import annotations

import argparse
import zlib

from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.dependencies import get_access_token
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import PlainTextResponse

verifier = StaticTokenVerifier(
    tokens={
        # 令牌字符串 -> claims；client_id 是“真实调用者身份”，必须随令牌透传到 Server
        "alice-readonly-token": {
            "client_id": "alice@company.com",
            "scopes": ["technews.read"],
        },
        "bob-readwrite-token": {
            "client_id": "bob@company.com",
            "scopes": ["technews.read", "technews.write"],
        },
    },
)

mcp = FastMCP("Tech Intelligence HTTP", auth=verifier)

_FAKE_NEWS = [
    {"title": "OpenAI 发布 GPT-5.2", "url": "https://example.com/openai-gpt52"},
    {"title": "Rust 1.90 发布", "url": "https://example.com/rust-190"},
]


def _require_scope(scope: str) -> None:
    """工具内最小权限校验（8.5.2）：调用者的令牌缺该 scope 就拒绝执行。"""
    access = get_access_token()
    if access is None or scope not in access.scopes:
        raise PermissionError(f"insufficient_scope: {scope}")


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> PlainTextResponse:
    """健康检查端点（8.5.1：进程/服务的启动与探活）。"""
    return PlainTextResponse("ok")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_news(query: str, days: int = 7) -> dict:
    """搜索最近 N 天的科技新闻（读操作，需要 technews.read scope）。"""
    _require_scope("technews.read")
    hits = [item for item in _FAKE_NEWS if query.lower() in item["title"].lower()]
    return {"query": query, "days": days, "items": hits[:5]}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def save_report(title: str, content: str) -> dict:
    """把一份简报存入情报库（写操作，需要 technews.write scope）。"""
    _require_scope("technews.write")
    access = get_access_token()
    executed_as = access.client_id if access is not None else "unknown"
    # 用稳定的哈希生成编号，保证每次运行结果一致（内置 hash 受随机种子影响）
    report_id = f"report-{zlib.crc32(title.encode('utf-8')) % 10000}"
    return {
        "saved": True,
        "id": report_id,
        "title": title,
        "executed_as": executed_as,  # 鉴权透传的证据：Server 知道“谁”在调用
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="技术情报资料库 HTTP Server")
    parser.add_argument("--port", type=int, default=8899)
    args = parser.parse_args()
    # MCP 端点: http://127.0.0.1:<port>/mcp ；健康检查: http://127.0.0.1:<port>/healthz
    mcp.run(transport="http", host="127.0.0.1", port=args.port)
