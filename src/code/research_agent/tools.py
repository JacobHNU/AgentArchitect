"""Mock 工具：search_news / fetch_page / boom。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=100)
    days: int = Field(default=7, ge=1, le=30)


class FetchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=8, max_length=500)


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArxivArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=5, ge=1, le=20)


class SearchGithubArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=100)
    language: str | None = Field(default=None, max_length=30)


class EmailArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to: str = Field(min_length=3, max_length=200)
    subject: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2000)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    side_effect: str = "read"
    timeout_s: float = 5.0
    # E7：用于 ToolResolver 的召回；不进入模型看到的 parameters schema
    tags: tuple[str, ...] = ()

    @property
    def parameters(self) -> dict:
        return self.args_model.model_json_schema()


@dataclass
class ToolResult:
    ok: bool
    data: Any | None = None
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class Tool(Protocol):
    spec: ToolSpec

    async def run(self, **kwargs) -> ToolResult: ...


MOCK_ARTICLES = {
    "https://example.com/openai-gpt52": {
        "title": "OpenAI 发布 GPT-5.2：推理与工具调用能力提升",
        "snippet": "OpenAI 发布 GPT-5.2，称复杂推理和工具调用能力提升，已通过 API 提供。",
        "content": "OpenAI 发布 GPT-5.2。官方称新模型在复杂推理、编码和工具调用方面提升，已通过 API 提供。",
    },
    "https://example.com/openai-gpt52-en": {
        "title": "OpenAI releases GPT-5.2 with stronger reasoning",
        "snippet": "OpenAI releases GPT-5.2 with stronger reasoning and tool use.",
        "content": "OpenAI releases GPT-5.2 with stronger reasoning and tool use. The model is available via API.",
    },
    "https://example.com/agent-sdk": {
        "title": "Anthropic 发布 Agent SDK 2.0，支持多智能体协作",
        "snippet": "Agent SDK 2.0 支持多智能体协作和更长任务。",
        "content": "Anthropic 发布 Agent SDK 2.0，支持多智能体协作、长任务和人工介入。",
    },
    "https://example.com/rust-190": {
        "title": "Rust 1.90 发布：编译器性能与异步生态改进",
        "snippet": "Rust 1.90 改进编译器和异步生态。",
        "content": "Rust 1.90 发布，编译器性能提升，异步生态继续完善。",
    },
}


class SearchNewsTool:
    spec = ToolSpec(
        name="search_news",
        description="搜索最近 N 天的科技新闻，返回标题、链接和摘要。",
        args_model=SearchArgs,
        side_effect="read",
        tags=("新闻", "news", "搜索", "search"),
    )

    async def run(self, query: str, days: int = 7) -> ToolResult:
        await asyncio.sleep(0.01)
        q = query.lower()
        items = []
        for url, article in MOCK_ARTICLES.items():
            haystack = f"{article['title']} {article['snippet']}".lower()
            if q in haystack or any(token in haystack for token in q.split()):
                items.append(
                    {
                        "title": article["title"],
                        "url": url,
                        "snippet": article["snippet"],
                        "source": "mock",
                        "days": days,
                    }
                )
        return ToolResult(ok=True, data={"items": items, "query": query}, meta={"count": len(items)})


class FetchPageTool:
    spec = ToolSpec(
        name="fetch_page",
        description="读取指定 URL 的正文节选。",
        args_model=FetchArgs,
        side_effect="read",
        tags=("网页", "page", "读取", "fetch"),
    )

    async def run(self, url: str) -> ToolResult:
        await asyncio.sleep(0.01)
        article = MOCK_ARTICLES.get(url)
        if not article:
            return ToolResult(ok=False, error="page_not_found", meta={"url": url})
        return ToolResult(
            ok=True,
            data={"url": url, "title": article["title"], "content": article["content"]},
            meta={"url": url},
        )


class BoomTool:
    spec = ToolSpec(
        name="boom",
        description="故意失败的测试工具。",
        args_model=EmptyArgs,
        side_effect="read",
        timeout_s=0.2,
        tags=("测试", "error"),
    )

    async def run(self, **kwargs) -> ToolResult:
        raise RuntimeError("boom")


class SearchArxivTool:
    spec = ToolSpec(
        name="search_arxiv",
        description="检索 arXiv 论文，返回标题、作者和摘要。",
        args_model=SearchArxivArgs,
        side_effect="read",
        tags=("论文", "paper", "research", "学术"),
    )

    async def run(self, query: str, limit: int = 5) -> ToolResult:
        items = [
            {
                "title": f"Agent planning with tool feedback ({query})",
                "authors": ["A. Researcher"],
                "url": "https://arxiv.org/abs/2601.00001",
                "abstract": "We study how observation feedback changes agent planning.",
            }
        ][:limit]
        return ToolResult(ok=True, data={"items": items, "query": query}, meta={"count": len(items)})


class SearchGithubTool:
    spec = ToolSpec(
        name="search_github",
        description="搜索 GitHub 仓库，返回仓库名、Star 数和链接。",
        args_model=SearchGithubArgs,
        side_effect="read",
        tags=("代码", "code", "repo", "github"),
    )

    async def run(self, query: str, language: str | None = None) -> ToolResult:
        items = [
            {
                "repo": "example/agent-runtime",
                "stars": 42,
                "url": "https://github.com/example/agent-runtime",
                "language": language or "Python",
                "query": query,
            }
        ]
        return ToolResult(ok=True, data={"items": items}, meta={"count": len(items)})


class SendEmailTool:
    spec = ToolSpec(
        name="send_email",
        description="发送邮件；有外部副作用，需要人工审批。",
        args_model=EmailArgs,
        side_effect="write",
        tags=("邮件", "email", "发送", "通知"),
    )

    async def run(self, to: str, subject: str, body: str) -> ToolResult:
        return ToolResult(
            ok=True,
            data={"to": to, "subject": subject, "sent": True},
            meta={"side_effect": "write"},
        )


class ToolRegistry:
    def __init__(self, tools: list[Tool]):
        self._tools = {tool.spec.name: tool for tool in tools}

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def specs(self) -> list[ToolSpec]:
        return [tool.spec for tool in self._tools.values()]
