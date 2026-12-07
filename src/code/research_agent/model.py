"""模型适配层：本轮只提供 ScriptedModel，用于 E1/E3/E10。"""

from __future__ import annotations

from typing import Protocol

from .contracts import ActionProposal, LoopState


class ModelAdapter(Protocol):
    async def propose(self, state: LoopState, feedback: str | None = None) -> ActionProposal: ...


class ScriptedModel:
    """按顺序返回预设提案，方便确定性测试。

    `feedback` 是请求级重试时回填的上一次错误说明；脚本模型忽略它。
    """

    def __init__(self, proposals: list[ActionProposal]):
        self.proposals = proposals
        self.index = 0

    async def propose(self, state: LoopState, feedback: str | None = None) -> ActionProposal:
        if self.index >= len(self.proposals):
            raise RuntimeError("ScriptedModel 没有更多提案")
        proposal = self.proposals[self.index]
        self.index += 1
        return proposal
