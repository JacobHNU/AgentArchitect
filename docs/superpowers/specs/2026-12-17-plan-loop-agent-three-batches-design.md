# plan_loop_agent 三批改造设计

**日期** 2026-12-17
**依据** [notebooks/13-代码设计稿.md](../../../notebooks/13-代码设计稿.md)（§3–§9 待实施设计）+ 五路代码侦察（2026-12-17，落点行号以当日工作区为准）
**状态** 已与用户确认范围与方案，待实施
**自足性** 实施所需的全部关键约定以本文件为准；[notebooks/13-代码设计稿.md](../../../notebooks/13-代码设计稿.md) 为原始设计稿（已入库，产物链接指向 outputs/ 本地目录，仓库内不含）。

## 1. 背景与目标

plan_loop_agent（第 13 课模块）已实现「Plan 澄清 → split 拆解 → TaskBoardLoop 执行 → 组装交付」，263 个离线测试全过（plan_loop_agent 215 + product_agent 48，product_agent 仅作金丝雀）。设计稿要求下一版打通「原始需求条款 → 计划 → 任务 → 正文证据」的结构化链路，并支持独立工件、按指纹局部重规划、滚动细化。

本设计覆盖设计稿三批改造的实施；设计稿 §9（成品质量对照，A/B/C 真实模型实验）**不在本次代码范围**，属批次完成后的验收测量活动。

## 2. 范围决策

- 实施设计稿 §8 全部三批（用户 2026-12-17 确认）。
- Notebook 13 走读与模块 README 同步随第三批完成。
- 不动 product_agent、requester.py 结构、12 课材料、框架选型（沿用 Pydantic + JsonRequester + 现有存储路径）。

## 3. 实施结构

**一份总设计 + 一份三阶段实施计划，严格按批次顺序实施，每批一个提交。**

契约层第一批一次定型，并预留三个钩子避免第二/三批返工：
1. `split_tasks()` 增量入参占位（`target_stages=None, current_board=None`，第三批启用）；
2. 结构化失败异常类型 `SplitValidationError`（携带 `.gaps`，返回类型不变）;
3. 多任务共槽与工件字段在 contracts 层预留（`Task.publisher` 等，第二批启用）。

## 4. 批次总览

| 批次 | 主题 | 主要文件（预计改动量） | 完成判据（设计稿 §8） |
| --- | --- | --- | --- |
| 一 | 打通条款和证据 | contracts.py +120~180；plan_mode.py 动 300~450/600；task_board.py +200~300；review.py 82→200+；loop.py、pipeline.py、demo.py、fallback.py、react.py、guidance.py 各几十~百余行 | 图书馆案例能从来源条款追到指标、任务、正文；研发案例能追到角色交接、模块失败复测、联调准入；原产品模板入口和分段续跑回归通过 |
| 二 | 独立工件和局部重规划 | loop.py +120~200；fallback.py +100~160；pipeline.py +110~170；task_board.py +80~150；demo.py +50~80；react/guidance 轻 | 修改一条复测规则只重跑关联任务及下游；中断恢复后无重复提交；同一章可消费多个工件 |
| 三 | 滚动细化与课程验证 | pipeline.py +50~80；task_board.py +40~80；loop/fallback/plan_mode/guidance/demo 轻；Notebook + README | 探索发现可展开下游，关键缺口阻塞消费方；前后两份任务图差异可解释 |

## 5. 贯穿不变量（每批门禁）

1. **默认值纪律**：所有新增契约字段 `default`/`default_factory`。17 处 `PlanRoundOutput` dict fixture、6+ 个文件的裸 `Task` 构造必须零改动通过。
2. **旧产物兼容**：`*_计划书.json` 与任务板 JSON 读入时缺新字段/缺版本 → 按旧版语义恢复（设计稿 §7.3）。`schema_version` 等一律可选。
3. **默认路径行为不变**：`run_plan_loop` 无新参数时行为等于现状；`verify()` 新参数 keyword-only 带默认；`invalidate_downstream()` 默认路径仍按槽位传播；`should_replan` 保持 `(bool, path, reason)` 返回契约；`review_conditions()` 旧壳保留（现有 4 个调用方 loop.py:133/136、pipeline.py、plan_mode.py、task_board.py 不改签名）。
4. **锁死清单（不得触碰）**：`Guidance` 恰 9 字段（test_qa_review_fixes.py:943）；`LENGTH_POLICY` 数值（test_v02_features.py:301-307 直接断言 `_DraftTask.model_fields`）；`decisions` 按 clarified 插入序编 D1..Dn（test_document_templates.py:102 断言 `'D1'`）；split payload 既有分节前缀（如 `【计划书】` 开头，test_document_templates.py:98）只能追加不能改；`InfoFrame` JSON 往返形状（test_qa_p1_independent.py:324）。
5. **自指反馈约束**：结构化缺口进重试 payload 时以 ID 引用（R4/T3/字段名），不回显违规原文（task_board.py:94-107 教训：回显原文会复现三连败）。
6. **循环导入**：新增共享类型（CriterionReview、指纹、触发记录等）一律放 contracts.py；fallback→task_board 若需 DAG 校验用延迟导入。
7. **测试门**：263 个存量测试中，默认路径断言零改动全过。**预期修订白名单原则**：仅当设计稿明文要求的行为变化迫使存量断言改变时才允许修订，每条在所在批次完成报告中列出（修订点 + 依据的设计稿条款）。第一批已知白名单：① §5 要求 N9 OutputError 连续收口路径（plan_mode.py:490-499）接入准备度检查，原「收口即 ready」用例（test_v02_features.py:197 一带，预计 ≤3 处）；② §7.3 要求 Loop 受阻时默认落缺口文件，allow_partial=False 不落盘的断言（test_qa_independent.py:208-238 一带）需在区分「交付文档」与「缺口记录」后更新。白名单外任何存量测试改动都算门禁失败。
8. **新导出同步**：contracts 新类同步 `__init__.py`（L15-28 imports、L35-56 `__all__`）。

## 6. 第一批 · 打通条款和证据

### 6.1 契约层（contracts.py）

新增（全默认值，除 `Requirement.id/text` 由程序分配后必填）：

- `RequirementMeasure`：`operator/value/unit/numerator/denominator/evidence_source` 全可选——设计稿 §4 JSON 示例（比例→分母、预算→金额单位）。
- `Requirement`：`id(R 编号)/text/kind(goal|scope|deliverable|constraint|acceptance)/status(confirmed|assumed|open)/severity/source_refs[list[str]]/measure`。
- `PlanStage`：`id(S 编号)/purpose/requirement_ids/depends_on/expected_artifacts/exit_criteria`；引用可解析、阶段依赖成 DAG——校验函数放 task_board.py（第一批在 split 侧调用），contracts 只承载模型不承载校验逻辑。
- `PendingGap`：`requirement_id/field/blocks`（设计稿 L116-119）。
- `CriterionReview`（从 review.py 私有 `_Finding` L15-21 升格）：`criterion_id/met/evidence/evidence_ids/content_fingerprint/failure_kind`；`failure_kind` 区分「评审失败」与「条件未达」。
- `TaskReviewResult`：任务 ID + `list[CriterionReview]` + 汇总裁决。
- `AnswerSource`（轻量）：答复/假设的决策来源记录（`requirement_id/field/answer` + `kind ∈ {user, material, assumed_auto, assumed_missing}`）。来源传入机制见 §6.2；提升规则：仅 `user` 可把 Requirement.status 提升为 confirmed，`material` 且原文明确条款可直接确认（设计稿 §4），`assumed_*` 一律记 assumed。

扩展（全带默认值）：

- `PlanContext` += `schema_version=1, revision=1, requirements=[], stages=[], pending_gaps=[], answer_sources=[], document_edited=False`（手改正文标记，见 §6.5）；`clarified/assumptions/open_items` 保持原形（兼容展示字段）。
- `Task` += `stage_id="", requirement_ids=[], acceptance_items=[]（文本+需求ID+最低线/目标线+检查方式，稳定编号）, input_refs=[]`；既有 `deliverable/done_when/result_slot/decision_ids` 不动。
- `TaskBoard` += `plan_revision=0, requirement_reviews=[], consumed_fingerprints={}`——第一批落字段但不写入（恒为空），第二批起计算+写入+比较。

禁止：给 `Requirement/PlanStage` 等新类加时间戳/随机 ID 进契约（板级 `model_dump()` 相等断言，test_qa_review_fixes.py:262）。

### 6.2 Plan 侧（plan_mode.py，本批主战场）

- **独立准备度函数** `readiness_gaps()`：目标/交付范围/必须限制/可执行产物/关键验收五维必须有责任阶段（PlanStage），并检查正文表达对象/数值/时间/前置条件；输出可处理条目（如 `R5.minimum_sample_size 缺失`、`阶段 S2 缺少承接工件`）。**启用条件（opt-in）**：`strict_completion=True` 或 `requirements` 非空；否则行为与现状完全一致。接入点：`context()`（L405-417）序列化前、N9 收口（L490-499）、`step()` 完成门（替代 `_readiness_gaps` L382-389）。
- `is_plan_completed` 降级为信号：无论模型声明如何，按实际草稿/条款/缺口评估准备度。
- **字段级澄清**：`AskUserItem` 增可选 `requirement_id/field`（dict 键仍是问题原文，AnswersProvider 签名不动）；step() ask 分支重写（L545-564）：答复按字段回填可核对部分，未覆盖字段继续 pending；问题仅在对应条款修正后清除（粒度从「轮」改「条款」，L554 discard 与 L511 corrections 整体清空两处改）。
- **空答复一律按假设收口（session 层永不记用户确认）**：session 收到空答复或缺失答复（含 EOF 部分返回的未答项）时，无论是否存在推荐项，一律按假设收口并记来源（`assumed_missing`）。**用户确认只发生在交互层实际收到输入时**：`cli_answers` 回车采纳可见推荐（pipeline.py:78-83）与 demo `_ask_freeform` 回车取默认都是 provider 层把推荐文本作为**非空答案**返回并标 `user`——这已是现有行为，session 无需也无法替交互层判断「用户是否真的按了回车」；`cli_answers` 遇 EOF 返回已答部分（pipeline.py:74-75），未答项缺失 → session 按假设。auto 路径（pipeline.auto_answers L57-64）行为保持等价，回归断言。
- **来源传入机制**：`AnswersProvider` 签名不动（dict[str,str]，问题原文为键）；provider 侧以可选属性 `answer_sources`（dict 问题原文→kind）携带来源，session 读不到该属性时按答案内容默认（非空答案=`user`，缺失=assumed_missing）。`pipeline.auto_answers`（--auto）把填充标记为 `assumed_auto`——程序自动采用默认建议记假设，**不得进入已确认条款**；`cli_answers`/demo 交互回调中用户输入或回车采纳可见推荐标记 `user`（主动采纳 → 用户选择）。回归断言：--auto 路径产生的验收口径条款 status 恒为 assumed；EOF 场景未答题不进 clarified。
- **预算**：`plan_round_budget()` 初始公式不动（test_document_templates.py:229-231 锁定）；每轮应用后按剩余关键缺口+待合并答复重估，受会话上限约束；规划轮数与轮内请求重试继续分账。同字段重复询问且答案证据无变化 → 保存阻塞原因退出。
- **三态**：session/context 显式 `plan_ready/plan_pending/plan_stopped` 属性（pipeline.py:629 派生逻辑改读属性，默认派生结果不变）；`plan_pending` 保存具体字段和最后答复。
- **revision**：接受有效修改单点递增（收敛在 draft.apply_ops 包装处）；resume 路径（L303-321）透传 requirements/stages/pending_gaps/revision/answer_sources。
- 来源可核对提取：`PlanRoundOutput` 增可选 `requirement_ops/stage_ops`（需求/阶段变更提议，带来源引用；校验器仿 L117-121 且对缺新键的旧 fixture 容忍）。

### 6.3 拆解侧（task_board.py）

- `_SplitOutput/_DraftTask/_SPLIT_SPEC`（L43-81）扩 stage_id/requirement_ids/验收项/输入输出引用；payload 按「来源条款 R 编号、阶段工件、模板章节、前置依赖」重组（L370-409，追加分节不改既有前缀）。
- 新增引用校验函数：stage/requirement ID 存在性、输入引用有产出方、必需需求覆盖（每条必需需求在适用阶段有明确负责验收条件；合并同槽时 requirement_ids 取并集——`_merge_same_slot` L175-181 的合并 update 要纳入新字段）。
- `_check_board_handoff`（L320-337）改逐条款复核：消费 review 新结构化入口，逐任务比对 deliverable/done_when vs 条款，返回需求 ID+任务 ID+原因+缺失字段；**无结构化条款时退回现有全局条件路径**（旧 PlanContext 兼容）。
- measure 数值程序核对：结构化值存在时精确比对（统计值/分母/计时节点/证据来源/待定状态单独核对）。
- 失败通道：`SplitValidationError(RuntimeError).gaps`；拆解重试耗尽与校验失败都携带结构化缺口。`split_tasks()` 返回类型不变；增量入参占位 `target_stages=None, current_board=None`。
- **部分失败保留规则**：重生成范围=仅有缺口的任务；合格任务保留 ID、语义与稳定引用（编号快照机制 task_board.py:239-254 扩展到新引用字段）；候选板合并规则=替换缺口任务、原样保留其余，合并后整体验证（DAG/引用/覆盖）通过才替换当前板，验证失败保留原板并落 `split_failed` 缺口。
- 覆盖检查接到现有重试循环（L411-505）；缺口消息以 ID 引用进 payload。

### 6.4 复核与执行（review.py / loop.py / react.py / guidance.py / fallback.py）

- review.py：新结构化入口 `review_requirements()`（逐准则 `CriterionReview`，含内容指纹；评审失败与条件未达分别记录），`review_conditions()` 改为旧壳（内部调新函数后折叠成字符串，行为逐字不变）。
- loop.py `verify()`（L90-150）：增 keyword-only 默认参数（requirements、consumed_inputs），返回现有 `ReviewVerdict` 并附 `list[CriterionReview]`（新字段）；外部直接调用方（test_plan_loop.py:18、react.py:125-129）零感知。
- `_payload()`（L270-301）：按 `requirement_ids` 过滤条款注入（相关条款+模板条件+上游已验收输入），无结构化条款时仍传整份计划书。
- run() 提交点（L436-453）：工件内容、摘要、证据、done 作为一个状态变更提交（输入指纹第一批不写入——`consumed_fingerprints` 恒空，见 §6.1；第二批起指纹进入提交单元并参与比较）；新增**可选** `persist_callback`（默认 None）支持逐次落盘，落盘失败按「最后有效快照」语义不抛出。
- react.py 透传结构化裁决（~15-30 行）；guidance.py Guidance 增可选条款摘要字段会破坏 9 字段锁 → **不改 Guidance**，条款摘要走 payload 追加段。
- fallback.py `grade_verdict` 改吃结构化逐项结果（保持关键词字典兜底）。

### 6.5 编排与持久化（pipeline.py / demo.py）

- **原子写 helper**（第一批落）：`_atomic_write_json/_atomic_write_text`（同目录临时文件 + `os.replace`，try/finally 清理），替换 demo.py:183/285/464/476/501、pipeline.py:270、plan_mode.py:252 六处直写。
- 版本字段写入（计划 JSON/任务板 JSON）+ 读取分支：缺版本 → 旧版路径照读（demo.py:189-198、511-529）。
- split 失败落盘：原 Plan + 候选缺口 + `split_failed`（demo.py:496-499 与 pipeline `_split_failed_result`（369 起）结构化 gaps）。
- 进度行补齐：准备度结论、上游失效（loop.py:438 触发点暴露）、当前缺口、下一个动作。
- Loop 受阻时默认路径也落缺口文件与任务板快照（`_write_gap_file` 条件放宽，注意 test_qa_independent.py:208-238 对 allow_partial=False 不落盘的断言——缺口文件名与交付文档区分，按设计稿 §7.3「按设置交付已验收部分和缺口」处理，冲突用例显式更新并列出）。

- **手改计划 Markdown 的识别与重校验**（防止正文与结构化状态分叉，设计稿 §7.3 兼容条款）：`.md`+同名 `.json` 读取路径（demo.py:193-196 现用 `model_copy(update={"document": ...})` 直接以手改正文替换）第一批增检测——比较 md 正文与 JSON 内嵌 document，不一致 → `PlanContext.document_edited=True`（新字段，默认 False）并在 progress 告警「计划正文已手改，与结构化状态可能分叉」；第二批增重校验——对差异做小节级解析，命中目标/范围/指标/依赖相关变化 → 视为 Plan 修订：`revision+1` 并走 `readiness_gaps()` 校验，未通过 → 拆解入口拒绝按旧口径拆解（返回 `plan_pending`，要求显式确认或恢复 JSON 正文）；未命中（纯文字润色）→ 保留展示编辑。

各入口返回点与保存物（§3.2 落地，分段入口与一体化入口共用同一准备度检查与停止原因函数）：

| 入口 | 返回点 | 保存物 | pipeline 自动推进条件 |
| --- | --- | --- | --- |
| `--stage plan` | Plan 运行结束即返回 | 计划 md+json、停止原因（ready/pending/stopped） | `plan_ready` 且确认设置满足 → 自动 split |
| `--stage split` | 准备度检查+拆解后返回 | 初始任务板 json，或原 Plan+结构化缺口（split_failed） | 板校验通过 → 自动 loop |
| `--stage loop` | 执行+终验收后返回 | 任务板终态快照、可交付正文、缺口 | 必需工件过最低验收 → 组装+跨章节复核 |
| `--stage pipeline` | 在相应阶段保存产物或缺口后停止 | 该阶段全部产物+停止原因 | 逐段自动推进，直至交付或明确停止 |

### 6.6 PendingGap.blocks 三层语义与条件式交付

`blocks` 记录缺口影响的判断，按层生效：

1. **Plan 层（plan_ready 门）**：缺口只影响后续阶段消费且存在条件式处理路径 → 不阻塞 `plan_ready`（作为附影响范围的开放项随计划交付）；缺口阻塞交付物定义或首阶段关键口径 → `plan_pending`。
2. **Split 层（局部展开）**：候选板校验范围按 `target_stages` 过滤——现有 `required_slots` 全覆盖检查（task_board.py:434-438）在增量模式下仅对已展开阶段生效，否则会拒绝只展开首阶段的候选板（校验函数第一批到位，第三批增量入口启用）。**阶段→必需产物的映射以已验证计划中 `PlanStage.expected_artifacts` 的声明为唯一依据**（含声明映射到的模板章节槽位，程序校验映射存在性），不从候选任务反推——反推会把「漏掉的章节」误判成「尚未展开」；已展开阶段的每项 expected_artifacts 必须有产出方与验收条件；下游展开条件 = 前置阶段 `exit_criteria` 满足。blocked 且可条件式的需求 → 消费任务以条件式验收交付（计算方法、观察表、「门槛待定只报告观察数据」的处理路径）；blocked 且不可条件式 → 消费阶段不展开，任务板记录等待与缺口。
3. **Loop/交付层（输出规则）**：条件式任务的验收标准=「方法与记录路径清晰可执行」，不要求真实观测结论。交付档位判定：`full` = 必需章节（发布者口径，见 §7）过最低验收且无影响必需交付主张的 blocking 缺口——用户只要试点方案时，条件式内容（计算方法+观察表+待定处理路径）写完整即可 `full`；`partial` = **仅在 `--allow-partial` / API `allow_partial` 开启时**写交付正文（已验收部分）+ 缺口清单，关闭时只保存任务板快照与缺口文件、不写交付文档；`blocked` = 缺少可评审的核心产物（必需章节无合格发布者产物，或核心任务全部受阻）→ 无论 `allow_partial` 与否都不写交付正文，只落快照+缺口。

第三批据此区分「当前阶段通过校验」（局部任务图发布条件）与「整板最终覆盖齐全」（交付门条件）。

## 7. 第二批 · 独立工件和局部重规划

- **工件模型**：`Artifact`（id/producer_task/content/content_fingerprint/version）进 contracts；`TaskBoard.artifacts={}`。**过渡形态**：`result_slot` 槽位语义不动（五文件硬编码的稳妥解法），板内允许多任务共槽，`Task.publisher=True` 标记发布者；`_merge_same_slot` 参数化为校验（不再强制合并）；组装消费发布者产物（assemble_with_gaps / assemble_board_document，pipeline.py:157-256）。
- **发布者资格与章节完成**：每个必需槽位恰一个 `publisher`（拆解/复核时程序校验唯一性）；非发布者任务（走查、检查类工件）只产工件、不填章。必需章节齐备的判定 = 该槽发布者任务 done 且其提交工件过最低验收且指纹有效——`review_board` 现按「任意 done 任务的槽位集合」判定（pipeline.py:464-465），第二批改为发布者集合判定，防止走查任务先完成导致章节被误判齐备。
- **工件版本**：工件重生成 → `version+1`，但 version 仅作内部记账；**消费者失效判定键 = content_fingerprint**（输入含需求版本、模板条件、上游工件指纹）。同内容重试 → 指纹不变 → 下游指纹匹配 → 复用不重跑。回归用例：同内容重试后下游任务状态与请求次数不变，仅 version 内部递增。
- **恢复后有效状态**：done+工件在+指纹匹配 → 有效复用；running 且无已提交结果 → pending（attempts 保留）；blocked 保持原状，仅 requeue 可复活；done 但指纹不匹配 → 结果降级为草稿并重调度。
- **指纹**：计算函数一次成型放 contracts（输入=任务定义+所引用需求版本+模板条件+上游工件内容摘要值）；loop 提交时写入 `consumed_fingerprints`；提交前重比较（执行期读到的 vs 当前值）。
- **失效**：`invalidate_downstream` 增指纹感知参数（默认路径不变）：内容真正变化 → 传递闭包失效，旧结果保留为草稿（`react_draft` 模式扩展到 direct：新增 `task.last_draft`）；仅展示信息变化 → 复用旧结果。
- **恢复归一**：载板后 running→pending（attempts 保留）、已完整提交结果直接复用（demo.py:266-268、loop.select L238-257 不改选择逻辑，只做恢复预处理）；中断快照命名 `*_任务板_快照.json`（避免劫持 `_latest` 后缀匹配 demo.py:66-70）。
- **七触发路由**（fallback.py 路由表替代字符串嗅探 `should_replan` L103-126）：① 请求超时/连接失败（用 `RequestError.retryable`，请求次数记录）≠ 鉴权配置错误（可恢复快照）；② JSON 结构错误回灌失败字段+允许形状，持续失败独立 `finished_reason`；③ 验收未达 → 任务回 pending 带缺失准则+证据，重试到预算，固有冲突/耗尽 → blocked，其他就绪分支继续；④ 用户补充 → 关联需求/准则/受影响任务，答案经 Plan 条款更新+校验后仅重排受影响分支（pipeline.continue_loop L274-358 扩展）；⑤ 上游工件变化 → 指纹 diff 决定失效闭包；⑥ 目标/条款变化 → Plan 版本递增，定位直接引用变化条款的任务及下游，局部任务图变更替换前验证 DAG/覆盖/工件引用（替代 pipeline.py:726-749 整板重拆全量替换）；⑦ review_board 失败 → 规则 ID+涉及章节+不一致证据，能定位章节重开对应任务，涉及规则确认回 Plan。
- `review_board()`（pipeline.py:447-476）返回结构化结果、旧 list 适配层；签名输入并入规则/上游指纹（正文、规则或上游变化使旧签名失效，§7.3）。
- `should_replan` 返回契约不变，新增结构化触发记录进 LoopReport。

## 8. 第三批 · 滚动细化与课程验证

- 启用 `split_tasks(target_stages=..., current_board=...)` 增量拆解：探索阶段先执行，产出的新任务图**先校验**（DAG/引用/覆盖，复用第一批校验函数）再发布；run() 主循环（loop.py:309-341）增外板变更再扫描挂点。
- Pipeline 推进循环重构（pipeline.py:643-666 一带）：具备依赖和输入的任务即开始执行，探索发现可展开下游，关键缺口阻塞消费方。
- **Notebook 同步**：13 笔记本走读更新（用脚本+原始字符串按 cell id 更新，见仓库编辑惯例）；`src/code/plan_loop_agent/README.md` 三阶段表与产物清单同步（快照文件清单变化）；根 README 配图枚举段补第 13 课配图项。
- 回归：前后两份任务图差异可解释；证据链（证据 ID → 工件 → 正文位置）可离线复查。三组成品的评分与对照属设计稿 §9 批后评估计划，不在本设计范围。

## 9. 数据流（验收主线）

```
原始需求/材料 → Requirement(id/kind/status/measure/source_refs)   [Plan 提取与澄清]
              → PlanStage(依赖 DAG, 退出条件)                      [模型提议, 程序校验]
              → PendingGap(requirement_id/field/blocks)            [未决缺口]
              → split: Requirement 覆盖检查 → Task.stage_id/requirement_ids/acceptance_items
              → loop: verify 逐准则 CriterionReview(证据+指纹) → TaskReviewResult 落板
              → 组装: 按模板消费通过最低验收正文 → review_board 规则级证据 → full/partial/blocked
```

验收判据：图书馆案例可从「80% 首次夜间到访者」条款追到 measure、消费任务与验收正文；研发案例可追到角色交接、模块失败复测、联调准入（离线注入 requester 驱动）。

## 10. 测试策略（TDD）

- 每批先写失败的行为测试再实现；新契约回归按 `test_p1_contracts_plan.py` 风格追加到同文件。
- §8 试验表选入（注入假 requester）：澄清只给 80%+分母无样本量 → 缺口保留+条件式方案；首轮编辑被拒末轮关键答复 → 待续状态保存续写；缺任务映射/错映射/依赖成环 → 定位到需求+任务+引用；只写 80% 换分母/虚构唯一归因 → 拆解复核定位任务、正文验收定位段落；待复测却写联调准入 → 全文验收阻止完整交付并可局部重跑；超时/评审不可用/快照中断/候选图错误 → 从上一有效快照恢复，指纹匹配的已验收任务继续有效；同内容重试（工件指纹不变）→ 下游不重跑（状态与请求次数不变，仅 version 内部递增）；EOF 中断回答 / --auto 自动采用 → 未答与自动采用项一律按假设收口、不进已确认条款；手改正文命中范围或指标 → 触发 Plan 修订校验，未通过时拆解入口拒绝按旧口径拆解。
- 门禁：每批结束时 263 存量（含 §5.7 声明的显式修订用例）+ 本批新增全过；`product_agent` 48 个不动。

## 11. 非目标

- §9 A/B/C 真实模型对照实验（批次完成后的验收测量，另行安排）。
- product_agent、feishu_agent 等其他模块改动。
- requester.py 结构、Agently 框架用法变更。
- 根 README 课程表格结构变化（仅第三批补配图枚举项与产物清单）。
