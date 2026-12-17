"""P1/D7（N1）：内层 ReAct——thought → action → observation。

两条硬边界：
1. 内层只处理当前任务：5 个 action 全部围绕 ``task``/``board``，不能切换任务；
2. 模型只能 ``submit``（提议完成），由程序 ``verify`` 裁决；草稿只写
   ``state.draft``，裁决 pass 后才由外层写入正式槽位。

五动作契约（设计稿 §5.2）：
- ``read_upstream(slot)``：只读上游摘要；
- ``write_draft(content)``：只写内层草稿，不碰 board.slots；
- ``check_done_when()``：只返回草稿缺口；
- ``submit()``：程序用 done_when/字数边界裁决；
- ``ask_user(question)``：暂停当前 milestone，转人工节点。
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

from .contracts import (
    Guidance,
    ReactState,
    ReActProposal,
    ReviewVerdict,
    Task,
    TaskBoard,
)
from .guidance import (
    NO_PROGRESS_LIMIT,
    ProgressLedger,
    build_guidance,
    escalate,
    judge_progress,
    signature,
)
from .requester import JsonRequester, OutputError, RequestError

REACT_SYSTEM = "你是单个文档任务的执行工匠，只在当前工位推进，不切换任务，不声称外部动作已完成。"

REACT_INSTRUCT = """只处理当前任务 {task_id}，从 5 个 action 中选一个：
read_upstream(slot) / write_draft(content) / check_done_when() / submit() / ask_user(question)。
先 thought 说明为什么选它，再给 action 与 args；args 必须是 JSON 对象。
注意：你只能提交 submit 提议；是否完成由程序用 done_when 裁决，不得自行宣布完成。
连续无进展时会注入换策略提示，不要重复已试过的相同动作与参数。"""

REACT_SPEC: dict[str, tuple[Any, str, bool]] = {
    "thought": ("str", "这一步为什么做：基于当前观察说明下一步意图", True),
    "action": ("str", "只能从 read_upstream/write_draft/check_done_when/submit/ask_user 选一个", True),
    "args": ("dict", "动作参数：write_draft 用 content；read_upstream 用 slot；ask_user 用 question", True),
}


class ReactOutcome(BaseModel):
    """内层回路的返回值：pass 才带可写槽位的正文。"""

    kind: str = Field(pattern=r"^(pass|blocked|failed)$")
    content: str = ""
    summary: str = ""
    question: str = ""
    feedback: str = ""
    observations: list[str] = Field(default_factory=list)
    steps: int = 0
    reason: str = ""


def _criterion_key(criterion: str) -> str:
    """把 done_when 抽成可检查的短键（程序层粗检查，不做语义断言）。"""
    cleaned = re.sub(r"[\s，。；：、（）()\[\]《》,.;:!！?？]", "", criterion)
    return cleaned[:8]


def _done_when_gaps(task: Task, draft: str) -> list[str]:
    criteria = list(task.minimum_done_when) or list(task.done_when)
    return [c for c in criteria if _criterion_key(c) not in draft]


def _summary_from_content(content: str, limit: int = 40) -> str:
    """P3-3：用正文首句（≤40 字）派生的概要，不把里程碑标题当概要。

    优先取首句；首句过长时在标点处收尾，没有合适标点才硬截并加省略号，
    避免截出半个词/半句话。
    """
    text = " ".join(content.split())
    if not text:
        return ""
    first = re.split(r"(?<=[。！？!?])", text, maxsplit=1)[0].strip()
    if len(first) <= limit:
        return first
    head = first[:limit]
    for idx in range(len(head) - 1, max(limit // 2, 0) - 1, -1):
        if head[idx] in "，、；,;：:":
            return head[:idx].strip() or head.strip()
    return head.rstrip() + "…"


def _upstream_slots(task: Task, board: TaskBoard) -> set[str]:
    slots: set[str] = set()
    for dep in task.depends_on:
        try:
            slots.add(board.task(dep).result_slot)
        except KeyError:
            continue
    return slots


def _to_generation_output(output: Any) -> Any:
    """把内层草稿载荷归一成 loop.verify 期望的 GenerationOutput。

    延迟导入避免 loop ↔ react 循环。无论 verifier 是 ``_default_verify``
    还是外层显式注入的 ``loop.verify``，拿到的都必须是同一个契约对象；
    直接传 dict 会让 ``verify`` 访问 ``output.need_info`` 时抛 AttributeError。
    """
    from .loop import GenerationOutput  # 局部导入：环只在运行时打开

    if isinstance(output, GenerationOutput):
        return output
    raw = output.model_dump() if hasattr(output, "model_dump") else output
    return GenerationOutput.model_validate(raw)


def _default_verify(task: Task, output: Any) -> ReviewVerdict:
    """延迟导入避免 loop ↔ react 循环；默认使用外层同一套 verify。"""
    from .loop import verify  # 局部导入：环只在运行时打开

    return verify(task, _to_generation_output(output))


def run_react(
    task: Task,
    board: TaskBoard,
    guide: Guidance,
    requester: JsonRequester,
    *,
    ledger: ProgressLedger | None = None,
    verify_fn: Callable[[Task, Any], ReviewVerdict] | None = None,
    progress: Callable[[str], None] | None = None,
    now_fn: Callable[[], float] | None = None,
    initial_draft: str = "",
    context: str = "",
) -> ReactOutcome:
    """跑内层 ReAct 到 submit 通过 / ask_user / 步数或时间预算耗尽。

    ``initial_draft``：P2-4——上次未完成（blocked/failed）时持久化的内层草稿，
    本次从该草稿继续，不必从空白重写。
    """
    state = ReactState(task_id=task.id, max_steps=task.max_steps,
                       draft=initial_draft or "")
    seen: set[str] = set()
    led = ledger or ProgressLedger()
    verifier = verify_fn or _default_verify
    clock = now_fn or time.monotonic
    started = clock()
    current_guide = guide

    def tell(msg: str) -> None:
        if progress:
            progress(msg)

    outcome = ReactOutcome(kind="failed", reason="react_max_steps_or_budget")
    while state.step < state.max_steps:
        elapsed = clock() - started
        if elapsed >= task.budget_s:
            outcome.reason = f"react_budget_s:{elapsed:.2f}s>={task.budget_s}s"
            break
        # P2-7：budget_left 统一语义为"剩余步数/轮数"（次数）；秒级时间预算只在
        # 上面的 elapsed 判定里使用，不再把两种单位混进同一个 Guidance 字段。
        current_guide = current_guide.model_copy(update={
            "budget_left": float(max(0, state.max_steps - state.step)),
        })
        if led.no_progress_streak >= NO_PROGRESS_LIMIT:
            current_guide = escalate(current_guide, led)

        payload = "\n".join([
            f"【软指引】{current_guide.model_dump_json(ensure_ascii=False)}",
            f"【任务】{task.id} {task.title}",
            f"【交付物】{task.deliverable}",
            f"【已确认决定与限制】{context or '（无）'}",
            f"【草稿】{state.draft or '（尚无）'}",
            f"【观察】\n" + ("\n".join(f"- {o}" for o in state.observations) or "（无）"),
            f"【已用步数】{state.step}/{state.max_steps}",
        ])
        try:
            proposal = requester.request(
                payload=payload,
                instruct=REACT_INSTRUCT.format(task_id=task.id),
                system=REACT_SYSTEM,
                spec=REACT_SPEC,
                ensure=["thought", "action", "args"],
                out_model=ReActProposal,
            )
        except (OutputError, RequestError) as exc:
            state.last_error = str(exc)[:240]
            state.status = "failed"
            outcome = ReactOutcome(kind="failed", reason=f"react_propose_error:{state.last_error}",
                                   observations=list(state.observations), steps=state.step)
            break

        sig = signature(task.id, proposal.action, proposal.args, state.draft)
        previous_draft = state.draft
        previous_obs = len(state.observations)
        evidence = ""

        # 规则 1：重复签名拒绝——不执行、只记账，仍消耗一步
        if sig in seen or led.has_signature(sig):
            note = "这一步已做过（重复签名），换策略或 submit"
            state.observations.append(note)
            state.step += 1
            led.append(judge_progress(state, board, previous_draft=previous_draft,
                                      previous_observations=previous_obs,
                                      signature_value=sig, evidence=note))
            tell(f"↻ {task.id} 第 {state.step} 步：{note}")
            continue
        seen.add(sig)

        if proposal.action == "read_upstream":
            slot = str(proposal.args.get("slot", ""))
            if slot not in _upstream_slots(task, board):
                evidence = f"read_upstream 拒绝：{slot} 不是当前任务的上游槽位"
            else:
                limit = 3000 if task.review_with_evidence else 160
                digest = str(board.slots.get(slot) or "")[:limit]
                # P3-4：证据文案对齐 judge_progress 的词表（含「读到」）
                evidence = f"read_upstream 读到 {slot}：{digest or '（上游未产出）'}"
            state.observations.append(evidence)

        elif proposal.action == "write_draft":
            content = str(proposal.args.get("content", ""))
            state.draft = content
            evidence = f"write_draft 完成（草稿 {len(content)} 字，未写正式槽位）"
            state.observations.append(evidence)

        elif proposal.action == "check_done_when":
            if task.review_with_evidence and state.draft.strip():
                checked = _to_generation_output({
                    "content": state.draft,
                    "self_check": [{"criterion": "草稿", "met": True}],
                })
                verdict = verifier(task, checked)
                evidence = "check_done_when：" + (verdict.feedback or verdict.kind)
            else:
                gaps = _done_when_gaps(task, state.draft)
                evidence = ("check_done_when 缺口：" + ("；".join(gaps) if gaps else "无缺口，可 submit"))
            state.observations.append(evidence)

        elif proposal.action == "submit":
            # P1-1：空草稿直接 submit 不得进入 verifier——GenerationOutput.content
            # 有 min_length=1，归一化会抛未捕获的 ValidationError 沿 loop.run 炸穿
            # pipeline。这里记一条观察、消耗一步、写进度账本后继续。
            if not state.draft.strip():
                note = "草稿为空，先 write_draft 再 submit"
                state.observations.append(note)
                state.step += 1
                led.append(judge_progress(state, board, previous_draft=previous_draft,
                                          previous_observations=previous_obs,
                                          signature_value=sig, evidence=note))
                tell(f"↻ {task.id} 第 {state.step} 步：{note}")
                continue
            payload_model = {
                "content": state.draft,
                # P3-3：pass 的 summary 取正文首句概要，不取里程碑标题
                "summary": _summary_from_content(state.draft),
                "self_check": [
                    {"criterion": c, "met": _criterion_key(c) in state.draft,
                     "note": "内层草稿关键词检查"}
                    for c in (task.minimum_done_when or task.done_when)
                ] or [{"criterion": "有草稿", "met": bool(state.draft), "note": "内检"}],
                "need_info": "",
                "need_info_default": "",
            }
            # QA Round 1：显式注入的 verify_fn=loop.verify 也只接 GenerationOutput，
            # 因此在调用任何 verifier 前先做统一契约归一，避免 dict 越界。
            try:
                draft_output = _to_generation_output(payload_model)
            except ValidationError as exc:
                # P1-1 契约兜底：归一失败同样转观察，不向上抛未捕获异常
                note = f"submit 载荷未过契约校验：{str(exc)[:120]}"
                state.observations.append(note)
                state.step += 1
                led.append(judge_progress(state, board, previous_draft=previous_draft,
                                          previous_observations=previous_obs,
                                          signature_value=sig, evidence=note))
                tell(f"↻ {task.id} 第 {state.step} 步：{note}")
                continue
            verdict = verifier(task, draft_output)
            if verdict.kind == "pass":
                state.status = "submitted"
                state.step += 1
                led.append(judge_progress(state, board, previous_draft=previous_draft,
                                          previous_observations=previous_obs,
                                          signature_value=sig, evidence="submit 通过验收"))
                tell(f"✓ {task.id} 内层 submit 通过（{len(state.draft)} 字）")
                return ReactOutcome(
                    kind="pass", content=state.draft,
                    summary=str(draft_output.summary), feedback=verdict.feedback,
                    observations=list(state.observations), steps=state.step,
                )
            state.last_error = verdict.feedback or "submit 未通过验收"
            evidence = f"submit 被程序拒绝：{state.last_error[:100]}"
            state.observations.append(evidence)

        elif proposal.action == "ask_user":
            question = str(proposal.args.get("question", ""))
            state.status = "blocked"
            state.question = question
            state.step += 1
            led.append(judge_progress(state, board, previous_draft=previous_draft,
                                      previous_observations=previous_obs,
                                      signature_value=sig, evidence=f"ask_user：{question}"))
            tell(f"? {task.id} 内层请求用户补充：{question}")
            return ReactOutcome(
                kind="blocked", content=state.draft, question=question,
                observations=list(state.observations), steps=state.step,
                reason="react_ask_user",
            )

        state.step += 1
        led.append(judge_progress(state, board, previous_draft=previous_draft,
                                  previous_observations=previous_obs,
                                  signature_value=sig, evidence=evidence))
        tell(f"· {task.id} 第 {state.step} 步：{proposal.action}｜{evidence[:80]}")

    state.status = "failed" if state.status == "running" else state.status
    outcome = ReactOutcome(
        kind="failed", content=state.draft,
        feedback=state.last_error, observations=list(state.observations),
        steps=state.step, reason=outcome.reason or "react_max_steps_or_budget",
    )
    tell(f"⛔ {task.id} 内层预算退出：{outcome.reason}")
    return outcome
