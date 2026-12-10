"""11 课：飞书卡片渲染——纯函数，输入数据输出卡片 JSON 字典。

三个区域模型对应 notebook 5.2 的卡片区域表：

- 进度卡：状态 / 进度 / 中间结果（工具证据摘要）；
- 最终卡：完整方案（单独一条消息，保证完整可读）；
- 澄清卡 / 错误卡：需要用户做什么 / 出了什么事。

这里不做任何网络调用；发送与更新在 gateway / events 里。
"""

from __future__ import annotations

from typing import Any


def _note_element(text: str) -> dict[str, Any]:
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": text}]}


def _md_element(text: str) -> dict[str, Any]:
    return {"tag": "div", "text": {"tag": "lark_md", "content": text}}


def progress_card(
    status_text: str,
    *,
    step: int = 0,
    tools_called: list[str] | None = None,
    findings: list[str] | None = None,
) -> dict[str, Any]:
    """进行中卡片：状态明确写"正在"，中间结果标注为证据而非结论。"""
    tools_called = tools_called or []
    findings = findings or []
    elements: list[dict[str, Any]] = [
        _md_element(f"**状态**：{status_text}"),
        _md_element(f"**进度**：第 {step} 步" + (f"，已调用：{'、'.join(tools_called)}" if tools_called else "")),
    ]
    if findings:
        evidence_lines = "\n".join(f"- {item}" for item in findings)
        elements.append(_md_element(f"**中间证据（进行中，非最终结论）**：\n{evidence_lines}"))
    elements.append(_note_element("方案生成后会单独发送完整结果"))
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": "团建规划 · 进行中"},
        },
        "elements": elements,
    }


def final_card(answer_markdown: str) -> dict[str, Any]:
    """最终方案卡：独立一条消息，不依赖中间更新是否成功。"""
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "green",
            "title": {"tag": "plain_text", "content": "团建规划 · 方案"},
        },
        "elements": [_md_element(answer_markdown[:4000])],
    }


def clarify_card(question: str, missing: list[str] | None = None) -> dict[str, Any]:
    """澄清卡：问什么、还缺什么，让用户一次补齐。"""
    elements: list[dict[str, Any]] = [_md_element(f"**需要你确认**：{question}")]
    if missing:
        elements.append(_md_element("**还缺的信息**：\n" + "\n".join(f"- {item}" for item in missing)))
    elements.append(_note_element("回复本条消息即可继续规划"))
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"tag": "plain_text", "content": "团建规划 · 需要补充信息"},
        },
        "elements": elements,
    }


def error_card(message: str) -> dict[str, Any]:
    """错误卡：失败原因与下一步（对应 notebook 5.2 的错误区域）。"""
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "red",
            "title": {"tag": "plain_text", "content": "团建规划 · 遇到问题"},
        },
        "elements": [_md_element(message[:2000]), _note_element("可修正信息后重新发起，已完成的部分不会丢失")],
    }
