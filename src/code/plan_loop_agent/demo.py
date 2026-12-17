"""第 13 课三阶段回路真实运行入口——四段可独立测试，文件串联。

用法（仓库根目录）：

    # 阶段 1：Plan 模式（交互回答提问 → 计划书）
    python -m src.code.plan_loop_agent.demo --stage plan
    python -m src.code.plan_loop_agent.demo --stage plan --auto   # 自动取推荐答案

    # 阶段 2：计划书 → 任务板（默认取最新的 *_计划书.md）
    python -m src.code.plan_loop_agent.demo --stage split
    python -m src.code.plan_loop_agent.demo --stage split --plan-file outputs/plan_loop_agent/xxx_计划书.md

    # 阶段 3：任务板 → 收敛 Loop → 交付文档（默认取最新的 *_任务板.json）
    python -m src.code.plan_loop_agent.demo --stage loop
    python -m src.code.plan_loop_agent.demo --stage loop --board-file outputs/plan_loop_agent/xxx_任务板.json

    # 或三阶段一次跑完
    python -m src.code.plan_loop_agent.demo --stage pipeline --auto

- `--auto`：Plan 提问与 Loop 中 blocked 的提问都取推荐答案（§2.8.4 假设用户选推荐答案）；
- 不带 `--auto`：终端逐题交互（选序号 / 直接输入 / 回车跳过按假设）。
- v0.2 开关（默认全关 = 与 v0.1 行为一致）：
  `--allow-partial`（F2 部分交付+缺口清单）、`--should-plan`（N12 信息充分直接生成）、
  `--mode react | --react`（D11 内层 ReAct）、`--replan`（N6 一次重规划）、
  `--confirm auto|stop|modify`（N17 计划书确认门）、`--slots`（自定义槽位列表）、
  `--document-type`（已注册类型或 auto）、`--template`（有序槽位与标题）、
  `--template-file`（完整 JSON 章节契约）。

产物写入 `outputs/plan_loop_agent/`（不入库）：
`*_计划书.md` → `*_任务板.json` → `*_交付文档.md`（Loop 轨迹在终端）。
"""

from __future__ import annotations

import argparse
import time
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from src.code.research_agent.llm import LLM_AVAILABLE, MODEL, PROVIDER

from .contracts import PlanConfirmResult, PlanContext, TaskBoard
from .loop import TaskBoardLoop
from .pipeline import (
    assemble_board_document,
    assemble_with_gaps,
    auto_answers,
    cli_answers,
    continue_loop,
    review_board,
    run_plan_loop,
)
from .requester import JsonRequester
from .storage import atomic_write_json, atomic_write_text
from .task_board import split_tasks
from .templates import DocumentTemplate, TEMPLATES, resolve_template

OUT_DIR = Path("outputs/plan_loop_agent")

DOC_TITLE = "AI 会议行动项跟进助手 产品设计文档"


def tell(msg: str) -> None:
    print(msg, flush=True)   # 流式输出：每行即时冲刷


def _latest(pattern: str) -> Path:
    files = sorted(OUT_DIR.glob(pattern))
    if not files:
        raise SystemExit(f"outputs/plan_loop_agent/ 下没有 {pattern}——先跑前序阶段")
    return files[-1]


def _print_board(board: TaskBoard, warnings: list[str]) -> None:
    for t in board.tasks:
        print(f"  {t.id} {t.title} → 槽位 {t.result_slot} 依赖 {t.depends_on or '无'}")
        print(f"     交付: {t.deliverable}")
        for c in t.done_when:
            print(f"     完成条件: {c}")
    for w in warnings:
        print(f"  [边界警告] {w}")


def _print_loop(report, run) -> None:
    for log in report.logs:
        note = f" — {log.note}" if log.note else ""
        print(f"  第{log.round}轮 {log.task_id or '-'} {log.verdict or log.action} {log.progress}{note}")
    print(f"  收敛原因: {report.finished_reason}")
    if report.open_questions:
        print("  未回答的问题:")
        for q in report.open_questions:
            print(f"    - {q}")
    if report.violations:
        print("  边界违规（需回退任务板修正，非用户可解答）:")
        for v in report.violations:
            print(f"    - {v}")


def _parse_slots(raw: str) -> list[str]:
    """--slots：逗号分隔的槽位键（去空、去重、保序）。"""
    slots: list[str] = []
    for item in (raw or "").replace("，", ",").split(","):
        key = item.strip()
        if key and key not in slots:
            slots.append(key)
    return slots


def _parse_template(raw: str):
    """解析有序槽位键或标题映射。

    支持 "key1,key2"（有序槽位键）或 "key1=中文名,key2=中文名"（标题映射）。
    """
    if not (raw or "").strip():
        return None
    items = [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]
    if not items:
        return None
    if any("=" in s for s in items):
        mapping: dict[str, str] = {}
        for s in items:
            key, _, title = s.partition("=")
            key = key.strip()
            if key in mapping:
                raise ValueError(f"章节编号重复：{key}")
            mapping[key] = title.strip() or key
        return mapping
    return items


def _confirm_template(candidate: DocumentTemplate | None, reason: str) -> DocumentTemplate | bool:
    if candidate:
        print(f"推荐交付物：{candidate.name}\n推荐依据：{reason}")
        print(f"推荐章节（{len(candidate.sections)} 项）")
        for index, section in enumerate(candidate.sections, 1):
            print(f"  {index}. {section.title}（{section.key}）")
        example = ", ".join(f"{section.key}={section.title}" for section in candidate.sections)
        prompt = "回车或 y 使用推荐，n 暂停，也可粘贴手填章节或输入模板 JSON 文件路径："
    else:
        print(reason)
        example = "goal=目标,steps=实施步骤,acceptance=验收条件"
        prompt = "请粘贴手填章节或输入模板 JSON 文件路径，回车或 n 保存并停止："
    print("手填时用逗号分隔「英文编号=章节名」。可调整顺序、增删章节。")
    print(f"可照抄本场景的示例：{example}" if candidate else f"可照抄的示例：{example}")
    while True:
        try:
            choice = input(prompt).strip()
        except EOFError:
            return False
        if candidate and choice.lower() in {"", "y", "yes", "确认"}:
            return True
        if choice.lower() in {"", "n", "no", "暂停"}:
            return False
        try:
            template_path = choice.strip('"')
            if "=" in choice and not template_path.lower().endswith(".json"):
                manual = resolve_template(_parse_template(choice))
                if candidate is None:
                    return manual
                original = {section.key: section for section in candidate.sections}
                sections = tuple(
                    original[section.key].model_copy(update={
                        "title": section.title,
                        "depends_on": tuple(key for key in original[section.key].depends_on if key in manual.keys),
                    }) if section.key in original else section
                    for section in manual.sections
                )
                return DocumentTemplate(
                    id=manual.id, name=candidate.name, sections=sections,
                    integration_checks=candidate.integration_checks if set(manual.keys) == set(candidate.keys) else (),
                    reader_facing=candidate.reader_facing,
                )
            return DocumentTemplate.model_validate_json(Path(template_path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"模板输入不可用：{exc}")


def _manual_template_after_failure(reason: str) -> DocumentTemplate | None:
    result = _confirm_template(None, reason)
    return result if isinstance(result, DocumentTemplate) else None


def _write_plan(path: Path, result) -> None:
    atomic_write_text(path, result.plan_document)
    if result.plan_context is not None:
        atomic_write_json(path.with_suffix(".json"),
                          result.plan_context.model_dump_json(indent=2))


def _read_plan(path: Path) -> tuple[str, PlanContext | None]:
    if path.suffix.lower() == ".json":
        context = PlanContext.model_validate_json(path.read_text(encoding="utf-8-sig"))
        return context.document, context
    document = path.read_text(encoding="utf-8-sig")
    sidecar = path.with_suffix(".json")
    if sidecar.is_file():
        context = PlanContext.model_validate_json(sidecar.read_text(encoding="utf-8-sig"))
        # B1（§7.3 兼容）：手改正文与结构化状态可能分叉——检测并标记，拆解入口据此拒绝旧口径
        edited = document.strip() != context.document.strip()
        return document, context.model_copy(
            update={"document": document, "document_edited": edited})
    return document, None


def _confirm_provider_for(mode: str):
    """--confirm 映射：auto=不设确认门（默认 P0 行为）/ stop / modify。"""
    if mode == "stop":
        return lambda _doc, _draft: "先按这个做"
    if mode == "modify":
        state = {"calls": 0}

        def _provider(_doc, _draft):
            state["calls"] += 1
            return "修改：补充验收与风险" if state["calls"] == 1 else "确认"

        return _provider
    if mode == "interactive":
        def _interactive(document):
            print(document)
            try:
                value = input("输入 y 确认、n 保存并停止，或直接填写修改意见：").strip()
            except EOFError:
                value = ""
            if value.lower() in {"y", "yes", "确认"}:
                return PlanConfirmResult(decision="confirm")
            if value.lower() in {"", "n", "no", "停止"}:
                return PlanConfirmResult(decision="stop")
            return PlanConfirmResult(decision="modify", note=value)

        return _interactive
    return None


def _loop_answers_provider(provider):
    """把 demo 的回答方式适配成 pipeline 的 AnswersProvider（问题卡列表 → 答案表）。"""
    if provider is auto_answers:
        return auto_answers

    def _answer(questions) -> dict[str, str]:
        answers: dict[str, str] = {}
        for q in questions:
            default = q.recommended_answer() or ""
            value = _ask_freeform(q.question, default)
            if value:
                answers[q.question] = value
        return answers

    return _answer


def _run_loop_stage(board: TaskBoard, provider, args, progress=tell, requester=None) -> int:
    enable_react = ((getattr(args, "mode", "direct") == "react")
                    or bool(getattr(args, "react", False)))
    allow_partial = bool(getattr(args, "allow_partial", False))
    template = getattr(args, "resolved_template", None) or board.template
    title = template.name if template else DOC_TITLE
    requester = requester or JsonRequester(progress=progress)
    plan_document = board.plan.document if board.plan else ""
    if not plan_document:
        try:
            plan_document = _latest("*_计划书.md").read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            pass
    loop = TaskBoardLoop(
        board, requester, progress=progress, plan_document=plan_document,
        enable_react=enable_react,
    )
    # 断点续跑：加载的终态板若已有 done/blocked——done 原样保留（不发请求），
    # blocked 重置为 pending 重跑（网络类阻塞常可恢复）
    if board.filled or any(t.status == "blocked" for t in board.tasks):
        n = loop.requeue_blocked()
        tell(f"续跑检测：已填槽位 {board.filled}/{len(board.slots)}，重置 blocked {n} 个后继续")
    # P2-1/P2-3：与 pipeline 共用同一套问答续跑编排（级联复活 + 提问预算用尽后按假设关闭）
    report, _asked = continue_loop(loop, _loop_answers_provider(provider), progress=progress)

    # 收尾：仍有 blocked 时提供"再试一轮"（网络抖动/临时失败常可恢复，§4.8）
    blocked_now = [t for t in board.tasks if t.status == "blocked"]
    if blocked_now:
        retry = True if provider is auto_answers else _ask_yes_no(
            f"还有 {len(blocked_now)} 个任务处于 blocked，重置后再试一轮？")
        if retry:
            loop.requeue_blocked()
            report = loop.run()

    _print_loop(report, loop)
    # 终态任务板写回：done/槽位保留，供 --stage loop --board-file 断点续跑
    final_board = OUT_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_任务板_终态.json"
    gaps = review_board(board, requester)
    atomic_write_json(final_board, board.model_dump_json(indent=2))
    print(f"终态任务板已写出 {final_board}")
    if allow_partial:
        assembly = assemble_with_gaps(
            board, summaries=loop.summaries, title=title,
            template=template,
            gaps=[*report.open_questions, *gaps],
        )
        document = assembly.document
        print(f"交付质量：{assembly.quality}")
    else:
        if gaps:
            print("跨章节验收待处理：" + "、".join(gaps))
        document = "" if gaps else assemble_board_document(
            board, summaries=loop.summaries, title=title, template=template,
        )
    if document:
        path = OUT_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_交付文档.md"
        atomic_write_text(path, document)
        print(f"\n交付文档已写出 {path}")
    else:
        print("\n槽位未填满，未组装（blocked 缺口见上）——缺口可见，不伪装完成\n"
              f"（可回答问题后用 --board-file {final_board.name} 断点续跑，done 任务不重跑）")
    return 0


def _ask_freeform(question: str, default: str = "") -> str:
    suffix = f"\n回车=采纳默认：{default}" if default else "\n回车=按假设跳过"
    try:
        return input(f"\n需要确认：{question}\n{suffix}\n你的回答：").strip() or default
    except EOFError:
        return default


def _ask_yes_no(prompt: str) -> bool:
    try:
        return input(f"{prompt}[Y/n]").strip().lower() not in ("n", "no", "否")
    except EOFError:
        return True


DEFAULT_ASK = "帮我们做一个 AI 会议行动项跟进助手，两周内给方案。"


def resolve_ask(stage: str, ask: str) -> str:
    """plan / pipeline 阶段启动时先让用户输入需求（回车=内置案例）；显式 --ask 直接用。

    split / loop 不消费需求原文——原样返回，也不触发输入提示。
    """
    if stage not in ("plan", "pipeline") or ask:
        return ask
    try:
        typed = input("请描述你的需求（直接回车=内置案例：AI 会议行动项跟进助手，两周内给方案）：").strip()
    except EOFError:
        typed = ""
    return typed or DEFAULT_ASK


def build_parser() -> argparse.ArgumentParser:
    """CLI 参数表（P2-2：暴露 v0.2 全部 opt-in 开关，默认全关=v0.1 行为）。"""
    parser = argparse.ArgumentParser(description="先问清 → 再计划 → 状态板收敛 Loop（第 13 课）")
    parser.add_argument("--ask", default="",
                        help="用户需求原文；不提供时启动后会先提示输入（回车=内置案例）")
    parser.add_argument("--auto", action="store_true", help="提问自动取推荐答案（默认交互式）")
    parser.add_argument("--stage", choices=["plan", "split", "loop", "pipeline"], default="pipeline",
                        help="plan=ask_user→计划书；split=计划书→任务板；loop=任务板→交付；"
                             "pipeline=三阶段一体化（run_plan_loop）")
    parser.add_argument("--plan-file", default="", help="plan / pipeline 续写或 split 读取的计划文件")
    parser.add_argument("--plan-rounds", type=int, help="覆盖 Plan 模型请求轮数上限，默认随场景计算")
    parser.add_argument("--board-file", default="", help="loop 阶段的任务板路径（默认取最新）")
    # ---- v0.2 opt-in 开关（默认全关）----
    parser.add_argument("--allow-partial", action="store_true",
                        help="F2：允许部分交付 + 缺口清单（默认关=槽位不满不组装）")
    parser.add_argument("--should-plan", action="store_true",
                        help="N12：启用 should_plan 判定（信息充分时走直接生成对照路径）")
    parser.add_argument("--mode", choices=["direct", "react"], default="direct",
                        help="任务执行模式：react=开启内层 ReAct（enable_react）")
    parser.add_argument("--react", action="store_true", help="等价于 --mode react")
    parser.add_argument("--replan", action="store_true", help="N6：允许一次重规划（默认关）")
    parser.add_argument("--confirm", choices=["auto", "interactive", "stop", "modify"], default="auto",
                        help="计划确认方式（interactive 在终端评审、提交修改或保存停止）")
    parser.add_argument("--slots", default="",
                        help="自定义槽位列表，逗号分隔（如 background,users）")
    parser.add_argument("--template", default="",
                        help="按顺序指定槽位及可选标题（如 roles=角色交接,gates=测试门禁）")
    parser.add_argument("--template-file", default="", help="读取完整 DocumentTemplate JSON")
    parser.add_argument("--document-type", choices=[*TEMPLATES, "auto"],
                        help="选择交付物类型，新计划默认推荐并确认章节")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.plan_rounds is not None and args.plan_rounds < 1:
        parser.error("--plan-rounds 至少为 1")

    if not LLM_AVAILABLE:
        print("未配置真实模型：请在 .env 设置 AGENT_PROVIDER 对应变量后重试")
        return 1
    print(f"provider={PROVIDER} model={MODEL}")
    resume_plan = None
    if args.stage in ("plan", "pipeline") and args.plan_file:
        try:
            _, resume_plan = _read_plan(Path(args.plan_file))
            if resume_plan is None:
                raise ValueError("续写 Plan 需要带结构化状态的计划书")
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    args.ask = resolve_ask(args.stage, args.ask or (resume_plan.user_text if resume_plan else ""))
    print(f"用户需求：{args.ask}\n")

    provider = auto_answers if args.auto else cli_answers
    enable_react = args.mode == "react" or args.react
    slots = _parse_slots(args.slots)
    required = slots or None
    if args.template_file and (args.template or args.slots):
        parser.error("--template-file 与 --slots 或 --template 冲突")
    try:
        template = (DocumentTemplate.model_validate_json(Path(args.template_file).read_text(encoding="utf-8-sig"))
                    if args.template_file else _parse_template(args.template))
        if args.document_type == "auto":
            if args.stage in ("split", "loop") or template is not None or required:
                parser.error("自动选择用于 plan 或 pipeline 阶段，且不能与显式章节配置同时使用")
            explicit_template = None
        else:
            explicit_template = (
                resolve_template(template, slots=required, document_type=args.document_type)
                if args.document_type or template is not None or required else None
            )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    args.resolved_template = explicit_template
    recommend_template = (
        args.stage in ("plan", "pipeline") and resume_plan is None and explicit_template is None
    )
    confirm_provider = _confirm_provider_for(args.confirm)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")

    if args.stage in ("plan", "pipeline"):
        print("\n=== Plan 模式 ===" if args.stage == "plan" else
              "\n=== 整体 pipeline：先问清 → 再计划 → 状态板收敛 → 组装 ===")
        t0 = time.perf_counter()
        try:
            result = run_plan_loop(
                args.ask, answers_provider=provider, progress=tell,
                required_slots=None,
                allow_partial=args.allow_partial,
                use_should_plan=args.should_plan,
                enable_react=enable_react,
                enable_replan=args.replan,
                confirm_provider=confirm_provider,
                template=explicit_template,
                document_type="auto" if recommend_template else None,
                template_confirm=_confirm_template if recommend_template and not args.auto else None,
                template_fallback=_manual_template_after_failure if recommend_template and not args.auto else None,
                plan_only=args.stage == "plan",
                plan_rounds=args.plan_rounds,
                resume_plan=resume_plan,
            )
        except (RuntimeError, ValueError) as exc:
            print(f"\n✗ pipeline 中止：{exc}")
            print("（常见原因：模型连续输出无法通过契约校验——可重跑一次，或换更具体的需求描述；"
                  "已生成的计划书可在 outputs/plan_loop_agent/ 查看）")
            return 1
        plan_path = OUT_DIR / f"{ts}_计划书.md"
        _write_plan(plan_path, result)
        print(f"计划条目 {len(result.draft.entries)} 个，已写出 {plan_path}")
        reason = result.report.finished_reason
        if args.stage == "plan" or reason in {"plan_pending", "plan_request_failed",
                                               "template_pending", "template_failed", "plan_stopped"}:
            print(f"停止原因：{reason}")
            for gap in result.extra.get("gaps", []):
                print(f"  - {gap}")
            if reason in {"plan_pending", "template_pending"} and result.plan_context is not None:
                print(f'继续编辑计划：python -m src.code.plan_loop_agent.demo --stage plan --plan-file "{plan_path.with_suffix(".json")}"')
            return 1 if reason in {"plan_request_failed", "template_failed"} else 0
        board_path = OUT_DIR / f"{ts}_任务板_终态.json"
        atomic_write_json(board_path, result.board.model_dump_json(indent=2))
        print(f"任务板 {len(result.board.tasks)} 个任务，{result.board.progress()}")
        for log in result.report.logs:
            note = f" — {log.note}" if log.note else ""
            print(f"  第{log.round}轮 {log.task_id or '-'} {log.verdict or log.action} "
                  f"{log.progress}{note}")
        print(f"  收敛原因: {result.report.finished_reason}")
        if result.extra.get("quality"):
            print(f"  交付质量: {result.extra['quality']}")
        if result.document:
            doc_path = OUT_DIR / f"{ts}_交付文档.md"
            atomic_write_text(doc_path, result.document)
            print(f"交付文档已写出 {doc_path}")
        else:
            print("本轮仍有待处理的交付缺口")
            for gap in result.extra.get("gaps", []):
                print(f"  - {gap}")
        print(f"\n全流程耗时 {int((time.perf_counter() - t0) * 1000)} ms")
        return 0

    if args.stage == "split":
        print("\n=== 阶段 2：计划书 → 任务板 ===", flush=True)
        context: PlanContext | None = None
        try:
            plan_document, context = _read_plan(Path(args.plan_file) if args.plan_file
                                                else _latest("*_计划书.md"))
            if context is not None and context.document_edited:
                print("⚠ 计划正文已被手改，与结构化状态可能分叉——"
                      "影响目标/范围/指标/依赖的修改请回 Plan 重新校验"
                      "（按新口径重新校验将在第二批接入，当前仅提示）")
            contract = explicit_template or (context.template if context else resolve_template())
            board, warnings = split_tasks(
                plan_document, JsonRequester(progress=tell), template=contract, plan=context,
                strict_review=bool(explicit_template or (context and context.strict_review)),
                progress=tell,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"\n✗ 拆任务失败：{exc}")
            gaps = getattr(exc, "gaps", [])
            if gaps:
                import json as _json
                gap_path = OUT_DIR / f"{ts}_拆解缺口.json"
                atomic_write_json(gap_path,
                                  _json.dumps(gaps, ensure_ascii=False, indent=2))
                print("结构化缺口已写出 " + str(gap_path))
                for gap in gaps:
                    print(f"  - [{gap.get('requirement_id', '?')}] "
                          f"任务 {gap.get('task_id') or '?'}：{gap.get('reason', '')}")
                if context is not None:
                    plan_sidecar = OUT_DIR / f"{ts}_计划书.json"
                    atomic_write_json(plan_sidecar, context.model_dump_json(indent=2))
                    print("原计划已保存 " + str(plan_sidecar))
            print("（可重跑一次，或把需求写得更明确后再试）")
            return 1
        board_path = OUT_DIR / f"{ts}_任务板.json"
        atomic_write_json(board_path, board.model_dump_json(indent=2))
        print(f"任务板（{len(board.tasks)} 个任务）已写出 {board_path}")
        print(f"总体目标（自计划书抄录）: {board.goal[:80]}")
        for key, zh in contract.titles.items():
            owners = [t.id for t in board.tasks if t.result_slot == key]
            print(f"  {zh}（{key}）: {owners or '⚠ 无任务覆盖'}")
        _print_board(board, warnings)
        print("\n（下一步：python -m src.code.plan_loop_agent.demo --stage loop）")
        return 0

    # loop
    try:
        board = TaskBoard.model_validate_json(
            (Path(args.board_file) if args.board_file else _latest("*_任务板.json")
             ).read_text(encoding="utf-8-sig"))
        if explicit_template and board.template and board.template != explicit_template:
            raise ValueError("当前模板与任务板保存的模板不一致，请从 Plan 按新模板拆分")
        if explicit_template and not board.template:
            if set(board.slots) - set(explicit_template.keys):
                raise ValueError("任务板槽位不属于所选模板")
            board.template = explicit_template
        dependencies = {task.id: task.depends_on for task in board.tasks}
        unknown = {key for values in dependencies.values() for key in values} - dependencies.keys()
        if len(dependencies) != len(board.tasks) or unknown:
            raise ValueError(f"任务编号重复或依赖指向不存在的任务：{sorted(unknown)}")
        TopologicalSorter(dependencies).prepare()
    except (OSError, ValueError, CycleError) as exc:
        print(f"任务板不可用：{exc}")
        return 1
    print("\n=== 阶段 3：状态板 Loop ===", flush=True)
    t0 = time.perf_counter()
    rc = _run_loop_stage(board, provider, args)
    print(f"耗时 {int((time.perf_counter() - t0) * 1000)} ms")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
