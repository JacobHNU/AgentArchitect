"""E7：ToolResolver 权限前置过滤与召回测试。"""

from __future__ import annotations

from src.code.research_agent.resolver import ToolResolver
from src.code.research_agent.tools import (
    FetchPageTool,
    SearchArxivTool,
    SearchGithubTool,
    SearchNewsTool,
    SendEmailTool,
)


def make_specs():
    return [
        SearchNewsTool().spec,
        FetchPageTool().spec,
        SearchArxivTool().spec,
        SearchGithubTool().spec,
        SendEmailTool().spec,
    ]


def test_e7_resolves_by_tags():
    palette = ToolResolver(make_specs()).resolve("论文 paper", top_k=3)
    assert palette.names[0] == "search_arxiv"


def test_e7_permission_filter_happens_before_recall():
    allowed = {"search_news", "fetch_page", "search_arxiv", "search_github"}
    palette = ToolResolver(make_specs(), allowed=allowed).resolve(
        "发送 邮件 email 通知", top_k=5
    )
    assert "send_email" not in palette.names
    assert len(palette) == 4


def test_e7_top_k_limits_palette():
    palette = ToolResolver(make_specs()).resolve("", top_k=2)
    assert len(palette) == 2


def test_e7_prompt_payload_excludes_internal_fields():
    palette = ToolResolver(make_specs()).resolve("新闻", top_k=1)
    payload = palette.prompt_payload()

    assert len(payload) == 1
    assert set(payload[0]) == {"name", "description", "parameters"}
    assert "tags" not in payload[0]
