# 内部量化 PM 架构恢复计划

状态：`ARCH-000` 规划基线；只定义后续串行任务，未启用新的产品运行时。日期：2026-10-12。任务状态以 [ROADMAP.md](./ROADMAP.md) 为准。

## 1. 目标与边界

恢复最初的产品职责：本机确定性 Workflow Orchestrator 按交易日历、行情和账户事件启动有界工作；内部 Main Agent（Autonomous Quant PM）协调按需执行的专业 Agent，形成 `TRADE / NO_TRADE / DEFER`；确定性领域 owner 独立裁决授权、价格、数量、风险、订单、成交和账本；Grok Bot 主要承接用户对话、受控操作和向用户展示通知。Main 是认知决策责任主体，Bot 是用户交互通道，Orchestrator 是非 LLM 的工作推进者。这延续 [系统架构](./SYSTEM-ARCHITECTURE-AND-LIFECYCLE.md)、[Agent 设计](./AGENT-AND-TOOL-DESIGN.md)、[ADR 0003](./adr/0003-agent-submits-trade-plans-not-orders.md) 和 [ADR 0006](./adr/0006-logical-multi-agent-on-demand-execution.md)。

此计划只覆盖研究及本机模拟；真实资金和真实订单路由始终禁止。保持单用户、可信本机部署边界，不扩展对抗性本地篡改、多租户或 RBAC 范围。每次只启动一个获得授权的 Roadmap 任务；本计划本身不授权部署、迁移、Bot 配置变更、激活模型或新增模拟开仓。

```mermaid
flowchart LR
    U[用户] <--> B[Grok Bot 对话与通知]
    B <--> G[Gateway 持久 Inbox / Outbox]
    C[交易日历与市场、账户事件] --> O[确定性 Workflow Orchestrator]
    G --> O
    O --> M[内部 Main Quant PM]
    M --> O
    O --> S[按需专业 Agent：Regime / Research / Strategy / Pre-trade Critic / Portfolio / Risk / Execution]
    S --> O
    O --> M
    M --> D[TradePlan / NO_TRADE / DEFER]
    D --> V[确定性验证与授权预检]
    V --> Z[仓位计算与风险预算预留]
    Z --> F[Final Gate 与 Risk Constitution]
    F --> X[模拟订单、成交、账本]
    X --> W[独立订单、持仓、风险与系统监护]
    X --> R[Post-trade Reviewer]
    R --> E[Experiment / Memory / Governance]
    E --> Q[后续研究输入]
    Q --> M
    O --> G
    W --> G
    R --> G
```

一次正常周期为：日历和事件给出可追溯 Trigger → Orchestrator 固定授权范围、来源与预算并建立任务 → Main 选取必要专家 → 专家产物有界汇聚且冲突可见 → Main 给出决策与解释 → 有交易意图时由 owner 重取执行时事实并依序裁决 → 模拟成交与独立保护持续运行 → 平仓后复盘、实验和有治理的学习 → Gateway 尽力向 Bot 展示。服务 heartbeat 只检查健康、租约与漏事件，**不等于每次唤起 LLM**。Bot 的五分钟例程不得成为交易决策的唯一驱动器；Bot 断线不停止本机研究、成交后的保护或账本工作。

简化时序如下（内部专家由调度器实际派发）：

```mermaid
sequenceDiagram
    participant U as 用户
    participant B as Grok Bot
    participant O as 系统调度器
    participant A as 内部主 Agent 与专家
    participant D as 风控、模拟执行与保护
    O->>A: 到交易时段或出现行情事件，启动研究
    A-->>O: 证据、完整交易计划或不交易原因
    O->>D: 校验计划、授权和风险
    D-->>O: 模拟执行结果或拒绝原因
    O-->>B: 已记录事实、解释与通知
    B-->>U: 展示结果
    U->>B: 为什么这样判断？或暂停新开仓
    B->>O: 传入问题或受控操作请求
    O-->>B: 证据化回答或实际操作结果
    Note over O,D: Bot 断线时，系统任务与既有保护继续
```

产品运行模型决定（2026-10-13）：用户指定内部 Main 使用 `gpt-6.1-sol`、`reasoning_effort=low`；此配置与开发模型路由分开。现有桌面应用附带 Codex 通道已完成精确模型/effort 的隔离探测，仍须通过 Main 任务资格与 SHADOW 绑定验收才能运行，不静默改用旧模型。

## 2. 已有资产与待核实接线

以下是代码可复用候选，不把类、回调、测试契约等同于现场已启用的 Main 模型调用。

| 现有位置 | 可复用内容 | `ARCH-001` 必须核实的缺口 |
|---|---|---|
| `agent_orchestration/workflow.py`、`v3_durable.py` | `WorkflowOrchestrator`、PostgreSQL workflow repository、租约/任务与状态引用 | 生产服务是否实例化这些对象并从事件自主推进 |
| `agent_orchestration/v3_cycle.py`、`v3_parallel.py`、`v3_runtime.py` | 有界 Cycle、协作预算、Main 合成和版本资格契约 | `BoundedAutonomyCycle` 仍以注入 `scan/decide` 回调为边界；核对真实运行模型、Tool 和 owner 命令接线 |
| `agent_orchestration/market_regime_agent.py`、`research_agent.py`、`strategy_agent.py`、`pre_trade_critic_agent.py`、`portfolio_agent.py`、`risk_analyst_agent.py`、`execution_advisor.py` | 角色产物、`TradePlanDraft` 与 Pre-trade Critic 契约 | 哪些专家只是规则/fixture，哪些有实际模型调用、独立 profile、预算与 trace |
| `channel_gateway/{durable,supervision,operator_commands}.py` | durable inbox/outbox、supervision card、受控命令 | 到 Grok Bot 的入站身份、主动送达和提供方确认是否有受支持接口 |
| `adapters/grok_*`、`adapters/tqsdk_owner_gate.py`、`accounting_settlement/persistent_simulation.py` | 现有 Bot operator 协议、`TradePlanDraft`、持续 Q4、持久模拟订单/成交/保护/账本 | 旧 Bot 提案 route 的唯一性和停用点；Bot 草案已含 `target_risk/max_loss/target_exposure/stop_condition`，但 owner 当前 `OwnerPlanPolicy.stop_ticks=2` 用固定 tick 重算止损，须设计语义可验证的转译 |
| `research_experiment/{opportunity_radar,experiment_manager,model_routing,mvp_executor_binding,runtime_version_registry}.py`、`adapters/research_model_payload.py` | 扫描政策、实验、模型 profile/执行绑定候选 | 已资格认证与 ACTIVE binding 区别、真实 provider/凭据/无头调用能力 |
| `learning_review/{post_trade_reviewer,memory_curator,lesson_validation}.py` | 源事实复盘、经验候选与验证 | 真实平仓事件至 Reviewer、实验、后续 Main 上下文是否自动连通 |

[产品模型路由文档](./LLM-SCENARIO-AND-MODEL-ROUTING.md) 仍标为 `PROPOSED — NOT ACTIVATED`。开发任务使用的 GPT-6 Sol/high 与产品运行 Main/专家的 ModelProfile 完全不同；现有资格候选不能推断已激活。`ARCH-001` 必须列出 provider、调用方式、资格与 activation、版本化 prompt/tool/schema、成本和失败降级的实测事实。不能推断 Grok Bot 订阅等于模型 API 凭据，也不能把 Grok Build CLI 当成用户的 Grok Bot。

研究事实按用途允许合格 PIT Q2/Q3；执行与保护必须达到相应 Q4/规则门槛。当前 Grok operator 的 Q4 发布上下文限制不自动扩展为全部离线研究的限制。现有 Grok 历史是报价及中间价采样，不是实际成交 OHLCV、成交量或持仓量；要求 K 线/量/OI 的策略必须接入有许可且适用的真实字段，否则 `DEFER`，不能把报价桶改名为蜡烛图。机会排序可由确定性特征与 Main 推理共同形成。专家可分析固定的 PIT 研究引用；当前 Grok 提案入口检查快照最长 30 秒，不能因 LLM 耗时而延长。提交交易前重取市场、账户、规则、授权和风险快照，重新验证或重新规划；旧机会过期只记 `STALE/DEFER`，不能作为当前订单补跑。

## 3. 产品契约与安全不变量

**策略意图。** Main/Strategy 提议入场条件、目标风险暴露、结构失效位/止损、退出与保护规则、期限、证据和反证。Pre-trade Critic 对可能交易的计划必须单独审查；高严重度异议未解决时 `NO_TRADE/DEFER`。这与 `MVP-R-005` 已批准的**研究实验主路径**并存：单 Research Agent + 确定性实验继续使用，研究 Critic 可为非阻断影子质检，不能代替交易前强制 Critic。

**最终权威。** Agent 只提交 `TradePlan`；owner 计算最终数量和可执行价格，可缩小或拒绝风险，不接受模型直接创建 Order。必须保存用户可见的 *requested* 与 *resolved/rejected* 入场、保护、数量及理由。策略结构止损须能由当前 `ProtectionIntent/StopPolicy` 表达且符合政策；不能静默改为 owner 默认的 2 tick 止损。无法表示或不合规时 `DEFER/REJECT`，由下一版可审查的计划重来。现有仓位的止损收紧、减仓、平仓意图走绑定 Position expected version 的规范 `RiskReductionRequest`/owner 命令，不能从聊天或 Agent 直接修改订单。

**自治范围。** 有效且持续的模拟 Mandate/Mode Scope 内，普通合格提案不需逐笔批准；触发 `ESCALATE` 或超范围才按既有可选 PlanApproval 协议办理。保持用户 2026-10-12 移除人为逐交易日续批的决定；不新加每日总暂停或续批。当前 AG 的持续有限模拟范围与 AU 的研究范围分开，扩展 AU 或其他品种需要各自资格、授权、规则和日历。`REJECT` 实验仅可做研究基线，不得暗中激活策略、Prompt 或 ModelProfile。

2026-12-14 用户将现有十合约本机模拟范围设为无授权截止日。固定账户、策略、合约范围及暂停与撤销机制继续有效。数据来源、合约规则、市场时段和单笔执行资格各有独立准入条件。

**独立守护。** 市场/订单/持仓/风险/系统 watcher、保护动作、账本与结算由确定性服务拥有；模型和 Bot 故障不得撤销已有保护。Agent Checkpoint 与业务事实分开。事件、任务、计划、owner 命令及通知有幂等键、租约围栏、恢复和来源链；重复回放不能重复开仓、成交或学习激活。研究与通知占用独立资源预算，不能挤占保护和结算。

**持仓命题。** 既有 V3 Thesis Watch 契约也须接到市场/时钟事件。语义监护发现假设失效时，只能提出带源事实的收紧保护、减仓或平仓请求，并由 canonical owner 校验 position expected version 和风险单调性；Agent 沉默或超时不妨碍硬保护。

**通知语义。** Gateway 区分 `RECORDED`（已入 durable outbox）、`ATTEMPTED`、`SENT`（本地适配器认为成功）、`PROVIDER_ACK`（若提供方有可核验确认）、`USER_READ`（只有确实存在回执时）。绝不能把“写入 outbox”或 CLI 输出写成“用户已收到”。Bot 离线时消息保留、去重并按优先级补送，本机决策和保护继续；关键通知逾期可记升级事件。主动 Grok 推送能力必须先验证；可选受支持的本机桥接/推送，或 Bot 主动查询持久 outbox 的 delivery-only polling。若两者都不能证明真正到达 Grok 对话，渠道 Acceptance 明确 `BLOCKED`，不偷换平台、不额外购买 API。

**消息场景。** 重大机会、`TRADE`、成交、退出、风险中断、实验结论和每日摘要逐项通知；例行 `NO_TRADE` 按交易日聚合，避免消息洪泛。用户问“为什么”时沿 Episode 的原始证据、原拟与系统裁决参数解释；用户纠正形成有来源的 Feedback，再进入 Hypothesis/Experiment 与验证，不能靠改 Prompt 自我训练。自然日期和交易所 `trading_date` 分开：例如 21:00 夜盘至次日 02:30 依交易所日历归属交易日；15:30 日报冻结须声明所覆盖窗口及后续夜盘归属，不能双计或漏计。

**十二角色启用矩阵。** 角色为逻辑责任，不要求十二个常驻进程或每次都调用十二个模型。任何必需角色不可用时给出 `DEFER` 或安全降级记录，不能由 Main 冒名代写。

| 角色 | 启用场景 | 失败处理 |
|---|---|---|
| Main / Quant PM | 每次内部自治决策与综合 | `DEFER`，不产生新计划 |
| Market Regime | 需要市场状态分型的机会筛选 | 缺少所需状态则 `DEFER` |
| Research | 新假设、证据更新、复盘反馈 | 保留研究待办，不阻断已有持仓保护 |
| Strategy | 形成交易候选和完整计划 | `NO_TRADE/DEFER` |
| Pre-trade Critic | 每个可能进入 owner 的 TradePlan | fail closed，拒绝进入授权链 |
| Portfolio | 每个拟进入自治模拟的交易计划，使用 owner 组合事实形成暴露建议 | 所需 artifact 或组合事实缺失则 `DEFER` |
| Risk Analyst | 每个拟进入自治模拟的交易计划，解释尾部风险；硬风险仍由 owner 独立裁决 | 所需 artifact 或风险事实缺失则 `DEFER` |
| Execution Advisor | 注册方式可比较时按需建议，首版可明确跳过并用受治理的确定性执行政策 | 不得延误保护；无可用政策则 `DEFER` |
| Post-trade Reviewer | 平仓后或要求复盘时 | 排队重试，事实不丢 |
| Experiment Manager | 冻结假设、复盘争议或研究测试时 | `NEED_MORE_DATA`/待办，绝不自动激活 |
| Memory Curator | 经验证的经验候选形成时 | 保留候选，默认记忆不变 |
| Governance | 资格、版本或策略激活请求时 | 保持原激活版本或拒绝新激活 |

## 4. 串行 Roadmap：每项单独授权和验收

`ARCH-000` 仅完成本文及路线图。以下全部是 `PLANNED`；每项完成须有隔离测试、可重放 Evidence、实际开发/独立复核模型和 effort，并在 ROADMAP/HANDOFF 改状态。交易或状态关键实现按开发模型政策由 Sol/xhigh 执行，独立 Sol/high 或 xhigh 复核。每阶段的切换点在证据不足时停在已安全工作的版本。

| 任务与依赖 | 具体产物及代码接点 | Acceptance / Evidence / 切换控制 |
|---|---|---|
| **ARCH-001 能力与契约审计**；依赖 ARCH-000 | 逐条画出当前生产 Main/模型/owner/Bot 消息路径，梳理上述复用代码、实际报价/OHLCV/量/OI 字段、迁移/配置、ModelProfile qualification 与 activation、headless provider 能力、Grok 主动通知/本机桥或拉取能力；只读盘点运行状态与租约。 | 可复现的调用链、数据/模型/渠道缺口矩阵和最小接口合同；可核验 Bot 入/出站消息方案或明确渠道阻塞；不改生产。冻结后续 shadow 输入、单一生产者键和通知状态含义。 |
| **ARCH-002 内部时钟与 Main shadow 纵切**；依赖 ARCH-001 | 将 Trading Calendar/行情/账户事件接到 `workflow.py`/`v3_durable.py`；接入经 ARCH-001 实测支持无头调用、已资格且按 OBSERVE/SHADOW 模式 ACTIVE 的 Main 产品 profile，形成来源明确的 `NO_TRADE/DEFER` 或 shadow 计划；恢复与租约记录。 | **首个可用里程碑**：无人发消息时，一个合格日历/事件周期触发一次真实 Main 调用、形成 trace 与 outbox 摘要；重放幂等，模型不可用时显式 `DEFER`；只读 shadow，不产单。无受支持 provider/ACTIVE profile 时任务阻塞，fixture 不计现场模型调用。heartbeat 不调用 LLM 的反例、夜盘/跨午夜和漏事件用隔离回放证明。 |
| **ARCH-003 必要专家与证据汇聚**；依赖 ARCH-002 | 接入 Market Regime、Research、Strategy、交易前 Critic、Portfolio、Risk Analyst 的有界子图；Execution Advisor 按注册执行方式决定调用或留下可审计的确定性政策跳过记录；复用 `v3_parallel.py`、角色契约与 artifact registry；核实用途授权的数据字段。 | 每次专家调用有 profile/prompt/tool/schema、输入来源、预算、截止、结果和冲突 trace；异议→补证或 `NO_TRADE/DEFER`；无真实量/OI 时相应策略明确 `DEFER`。必需角色失败不得 Main 代写；真实 LLM 调用与仅确定性工具标明。研究单 Agent 实验路径仍可独立运行。 |
| **ARCH-004 完整 TradePlan 与 owner 集成**；依赖 ARCH-003 | 版本化入场/退出/保护/风险意图、策略结构止损到可执行 StopPolicy 的校验；接到现有 preflight、sizing、reservation、final gate、Risk Constitution、`persistent_simulation.py`、RiskReductionRequest，接通市场/时钟触发的 Thesis Watch。 | 隔离模拟中见 requested→resolved/rejected→order/fill/ledger 完整谱系；止损不被 2 tick 默改，过期重取快照；失败、重复、并发、重启、有仓保护和 expected version 契约全部通过。真实路由继续禁用。 |
| **ARCH-005 复盘、实验与可验证学习**；依赖 ARCH-004 | 平仓事件自动进入 Reviewer，随后冻结假设、确定性实验、Memory/Governance 评估，再作为有来源的后续研究输入；复用 learning_review/research_experiment。 | 成交→复盘→实验结果→后续决策来源链可重放；`REJECT` 绑定确切假设、策略、范围和时域，只影响适用候选，不激活；后续决策消费结果并说明维持或改变判断，隔离对照证明适用情形下的敏感性。复盘积压和重试不丢。 |
| **ARCH-006 Bot 交互、通知与操作**；依赖 ARCH-005；传输能力先由 ARCH-001 审计 | 将现有 durable inbox/outbox、supervision、operator 命令映射到 Grok Bot；用户问答、状态、暂停/恢复、报告与重大事件通知；验证受支持送达方式。 | 真 Bot 对话可核验完整消息/回执级别，断线期间本机继续、恢复后补送去重；若仅拉取则明确交互延迟和 `SENT` 语义；无渠道则 `BLOCKED`，但内部 shadow 仍可继续。无 UI timer 研究依赖。 |
| **ARCH-007 shadow→有限模拟受控切换**；依赖 ARCH-006 | 对稳定的 account + decision_scope/strategy 设唯一决策生产者，配置版本与单调 generation/fence 只是该绑定的当前值；shadow 对照旧 Bot 决策；先处理旧 Bot research lease、未完成复盘与日报；在安全窗口切换 proposal route 和旧 timer。 | 跨配置版本也只允许一个 writer，旧租约/排队提案在切换后由 fence 拒绝，账户共用风险预算；shadow 零订单；确认旧租约 drain/revoke、未完成报告迁移、业务事实/Agent checkpoint 分离和有仓保护不中断。只有受控切换时禁用旧 Bot 提案 route/timer。失败则暂停**新**开仓、继续保护与人工控制；经独占性验证才可回到上一安全版本，绝不盲目恢复旧 Bot trader。 |
| **ARCH-008 完整现场验收**；依赖 ARCH-007 | 冻结一份交易日观测协议、断网/重启/跨夜回放、通知证据与最终用户报告。 | 默认观察一个完整合格交易日，覆盖日盘、夜盘、跨午夜及必要的故障恢复演练；不恢复 30 天门槛。须证明独立于人工提示的触发、真实 Main/专家 traces、计划与 owner 决策、保护/账本、Bot 离线自治、复盘实验影响、关键不变量。无人值守 `NO_TRADE` 可通过自治子项；若没有自然交易机会，现场交易→复盘子项保持 PENDING、整体不标 COMPLETE，继续观察或在用户明确授权的工程模拟机会中补证；隔离 fill 测试只证明机制，不能冒充现场证据。无经济绩效承诺。 |

任务切分是依赖顺序，不是交付日期承诺。`ARCH-002` 的 shadow 是第一项用户能观察到的内部自治能力；`ARCH-008` 才是最终使用体验验收。市场自然机会等待时间与工程完成时间分开记录。

## 5. 精确切换与可见验收示例

切换前先冻结生产配置与当前账户/订单/持仓快照；新旧路径在 shadow 期间，新路径不产生订单；旧路由仅在既有授权、暂停状态及门禁允许时运行，不因 shadow 启动而恢复已暂停的账户。单一生产者围栏的**唯一键**是稳定的 `account_id + decision_scope/strategy_id`，绑定内容才是当前 `config_version + monotonic generation/fence + producer_id`；配置换版不能产生第二个 writer。将旧 Bot 已领取研究工作 `drain` 或 `revoke`，旧队列提案在切换后须被新 fence 拒绝，再交新 Main；同一账户共享风险预算也按 owner 原子约束。历史 Bot 复盘、日报、通知保持可读取与待送，不回写旧业务事实。切换只能在 owner 的受控窗口执行，若存在仓位则守护及旧确约订阅不间断，重启按有仓门禁处理。回滚状态为暂停新 OPEN、继续既有保护/平仓/账本和人工控制；只有证明旧版本独占且与当前业务 schema/状态兼容，才考虑恢复上一安全版本。

验收报告给用户展示一个具体 Episode，例如：“夜盘日历触发 → Main 与 Strategy/Pre-trade Critic 对 AG 的当前证据给出计划或 `NO_TRADE` → 如有计划，展示原拟入场 14919、结构止损 14925、目标风险，以及系统新鲜行情复核后的实际入场/保护/手数或拒绝原因 → 后续成交/退出由 owner 与 watcher 执行 → 复盘列出真实费用与净结果 → 一次冻结实验得到 `REJECT` 并在下一次适用假设分析中被引用、解释候选为何跳过或仍可研究 → Bot 离线期间消息入 outbox，恢复后在真实 Grok 对话核验送达级别”。示例数字仅说明报告格式，不能用作模拟事实或强迫自然成交。

`GROK-006` 已验收的 Bot 主导模拟闭环和历史 Evidence 保留；`GROK-007` 旧目标因用户改架构而 `SUPERSEDED_BY_ARCH-000`，其未完成的无人值守节奏与 start/resume 证据分流至 `ARCH-001/002/006/008` 的新架构验收，不宣称已通过。旧日报/周报与启停功能可复用，是否在新路径可用仍按新任务复验。

## 6. 文档交付与复核记录

本轮只交付规划文档。GPT-6 Sol/high 起草并接受独立 GPT-6 Sol/high 的初步问题反馈；两执行身份随后遇到 usage limit，独立终审未完成。协调器修正已知问题并完成文档一致性检查，精确模型 profile 与 effort 未暴露。此记录不代表任何 ARCH-001..008 实现或产品验收通过。检查结果与执行身份见 [ARCH-000 Evidence](../evidence/arch-000/plan-2026-10-12.json)。
