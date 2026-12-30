# ARCH-001 能力与契约审计

审计日期：2026-10-13。范围为当前工作树的源代码、迁移、配置与可重放的本地检查。本文的 `WIRED` 只指列出的具体路径；`IMPLEMENTED_NOT_WIRED` 指代码接口存在但未在当前 Grok simulation service 入口实例化；`UNVERIFIED` 指缺少现场或提供方证据；`UNSUPPORTED` 指现有接口明确没有该语义。运行状态与提供方可用性由同任务的现场只读证据单独补充，源代码不能证明进程正在运行。本文不激活任何产品 Main profile 或新提案路由。

## 1. 当前调用链

| 路径 | 可复核调用链与结论 |
|---|---|
| 当前模拟服务入口 | `scripts/run_grok_simulation_service.py:528` 的 `main()` 建立 TqSdk 报价采集与 30 秒新鲜度政策；`:686-721` 实例化 `TqCaptureSource → OperatorProcessor → SimulationRuntime` 并把快照查询回调接给 operator。`src/futures_agent_os/adapters/grok_simulation_runtime.py:159-323` 的 `run()` 抢单例 advisory lock、恢复保护、循环采集、消耗行情、发布 Bot 上下文/复盘任务及处理 operator 命令。状态：`WIRED`。该入口没有实例化 `WorkflowOrchestrator`、`AutonomyWorkflowOrchestrator`、`BoundedAutonomyCycle` 或模型 provider；此结论只限于该入口。 |
| Bot 研究与提案 | `grok_operator.py:1144` `publish_context()` 发布带快照 ID/哈希、合约、交易日、双边报价和 30 秒截止的 `RESEARCH_CONTEXT`；`:1942` `tasks.claim` 使用租约；`:2145` `_proposal()` 接受 `NO_TRADE` 或 `OPEN` 草案；`:1325-1423` `proposal.submit` 校验后调用 `ContinuousSimulation.accept_proposal`。`persistent_simulation.py:200-330` 以请求键去重、重验快照并调 `owner_materialize_trade_plan()`。状态：`WIRED`，认知提案来自 Bot/operator 通道，不是内部 Main 服务。 |
| 模拟 owner | `tqsdk_owner_gate.py:57-153` 由精确快照和规则重算方向侧报价、最小手数、止损、最大损失，产出 TradePlan；`persistent_simulation.py:200` 之后由 owner 判断风险、创建模拟订单；`:525` 行情消费触发成交/保护。状态：`WIRED` 于旧 Bot 路径；新 Main 到 owner 的完整映射未接。 |
| 内部 workflow | `agent_orchestration/workflow.py:1-13` 是只读研究工作流；`v3_durable.py:263-290` 定义 `AutonomyOwnerPort` 与 repository 协议，`:330-407` 以注入 owner 执行各阶段；`:493` 有 PostgreSQL repository。`migrations/versions/0009_v3_002_autonomy_workflow.py:18-63` 把 checkpoint 保存在 `agent_checkpoint`。`v3_cycle.py:64-108` 的 `BoundedAutonomyCycle` 只运行注入的 `scan/decide` 回调，`:111` GoldenCycle 也是注入回调。`v3_parallel.py:1-110` 定义有界 fan-out/fan-in。状态：`IMPLEMENTED_NOT_WIRED` 到当前模拟服务入口；接口或迁移不能证明现场 Main 调用。 |
| 专家 | `market_regime_agent.py:131`、`research_agent.py`、`strategy_agent.py:246`、`pre_trade_critic_agent.py:89`、`portfolio_agent.py`、`risk_analyst_agent.py:175`、`execution_advisor.py:218` 有角色产物/验证或注入端口；没有在上述生产入口装配为一次 Main 调用的专家图。状态：`IMPLEMENTED_NOT_WIRED`。不能把这些类的存在记作独立模型运行。 |
| 通知与交互 | `grok_operator.py:1267-1323` 把命令结果写 `fao.grok_operator_outbox`，`migrations/versions/0014_grok_004_operator.py:17-69` 保留命令、任务、结果表；`cli.py:68-101,921` 提供本机查询/提交入口，Bot skill 用 `tasks.claim`、`tasks status` 和 `operator market history`。这是本机持久查询，状态 `WIRED`。`channel_gateway/durable.py:350,607,668,976` 有通用 durable outbox/retry；`channel_gateway/runtime.py:34-75` 只装配 Feishu adapter。Grok 主动推送、提供方 ACK、用户已读的受支持传输均 `UNVERIFIED`；不能把 outbox 行写成用户收到。 |

## 2. 数据、模型、渠道缺口矩阵

| 能力 | 当前证据 | ARCH-002/006 缺口 |
|---|---|---|
| 报价 | `grok_simulation_runtime.py:771-807` 从 TqQuoteWindow 组装 typed snapshot；`grok_operator.py:1144-1175` 只给 Bot bid/ask、bid/ask size 和来源。`grok_quote_history.py:33-105,120-155` 只读已消耗 Q4 bid/ask，5 分钟 `midpoint_open/high/low/close` 是采样报价统计。状态 `WIRED`。 | 报价中间价桶不等于成交 OHLCV；此路径不发布真实成交量或 OI，状态 `UNSUPPORTED` 于当前 Bot 历史接口。`market_snapshots.py:185-265` 的 `MarketObservation` **可表达** BAR、volume、open_interest，不能推出当前采集已供给这些字段。需要量/OI 的策略在实际数据证明前 `DEFER`。 |
| 质量与新鲜度 | `market_snapshots.py:1205-1240` 按用途门槛：研究 Q2、执行 Q4；`:566-620` 做用途资格判断。当前服务 `run_grok_simulation_service.py:671-684` 对所有用途设置 30 秒/连续时段新鲜度政策；Bot 发布入口 `grok_operator.py:1144-1151` 另要求 Q4 执行资格，Bot 提案 `grok_operator.py:2167-2181` 再限制 30 秒。 | ARCH-002 shadow 研究可用合格 PIT Q2/Q3 事实；这不放宽 ARCH-004 提交前新鲜 Q4/账户/规则/授权/风险重取。不能让 LLM 耗时延长当前 30 秒 Bot 提案窗口。 |
| 模型 provider | `adapters/openai_responses.py:27-45` 有真实 OpenAI Responses SDK transport；`adapters/codex_app_server.py:73-148,212-225` 有官方 Codex App Server 无头 transport，禁用内建工具并用临时只读目录。`scripts/run_mvp_r_replay.py:276` 与 `run_mvp_r_pivot.py:312` 实际实例化 Codex provider 作离线 MVP-R 研究运行。状态：离线 runner `WIRED`，新 Main 产品服务 `IMPLEMENTED_NOT_WIRED`。 | 本机 SDK/CLI 代码本身不证明运行可用性。第 3 节的 Terra 探针只证明一次无工具调用成功；Sol 探针失败，成本金额不可用。两者不证明 Grok Bot 订阅是 API 凭据。仍需为 Main workload 单独证明输出契约、资格收据、ACTIVE shadow binding 与失败降级，不购买 API、不偷偷换 provider。 |
| 资格与激活 | `model_routing.py:164-235` 的 `ModelProfileRevision` 绑定 workload/provider/runner/auth/model/effort/prompt/schema/toolset/capability/qualification；`:1120-1200` 的 activation 与 `ResolvedRunConfig` 要求确切 qualified profile；`runtime_version_registry.py:42-79` 有内存 register/qualify/activate。产品方案 `LLM-SCENARIO-AND-MODEL-ROUTING.md:3` 标 `PROPOSED — NOT ACTIVATED`。 | 该文档标签不是全局数据库状态证明；但当前服务入口没有 Main 的 profile resolver/activation binding。应只读核对实际 registry/config/资格收据，并以新 workload 资格和 `OBSERVE/SHADOW ACTIVE` binding 作为 ARCH-002 门槛。离线 MVP-R activation 不能沿用作自治 Main。须记录 prompt/tool/schema 版本、确切实际模型/usage/成本、deadline、失败码和显式 `DEFER`；不可静默 fallback。 |
| Grok Bot 消息 | `grok_operator.py:615-702` 接收本机命令、`1267-1323` 写结果 outbox；`cli.py:921` 可读；`skills/futures-agent-os-simulation/SKILL.md:43-44` 指导 Bot 定时领取工作。状态：本机 pull/query `WIRED`。 | Bot 主动通知 API/本机桥接 `UNVERIFIED`；Bot 自发 delivery-only polling 的持续性、延迟、去重、对话展示和回执同样 `UNVERIFIED`。ARCH-006 真 Bot 验证前，渠道结论是 `BLOCKED`，当前查询能力不能代替送达证明。 |
| 迁移与运行状态 | `0009_v3_002` 的 `agent_checkpoint` 工作流表与 `0014_grok_004` 的 `fao` 命令表分开；Grok 服务有 advisory lock，Bot work 有 10 分钟租约 (`grok_operator.py:1942-1997`)。 | 源码不能证明现场 schema 版本、运行进程、旧 Bot 租约数、队列、账户暂停/保护状态。只读现场快照须单独附证；不修改 service/DB/Bot。 |

## 3. 现场只读快照与其证明范围

`evidence/arch-001/runtime-observation-2026-10-13.json` 记录 2026-10-12 17:44:53 UTC（北京时间 10 月 13 日 01:44）的实际读回：本机服务 `RUNNING`，launchd PID 85887，心跳及报价新鲜，账户 `paused=true`、空仓、零挂单，`execution_authority=false`。这是**单时点**快照，不能保证后续状态未变；ARCH-002 不得因新鲜报价自动解除暂停或开启旧提案。此文件目前不含旧 Bot research lease/排队提案的只读统计，因此 ARCH-007 切换前仍需另行盘点。

同一快照只读识别本机 Codex 账号类型为 ChatGPT，CLI/model catalog 仅列 5.6 系列。catalog 是发现结果，既不代表当前可成功调用，也不代表产品资格或激活；开发实施的 GPT-6 Sol/high 与此独立。同任务的连接性 probe 已另存两份 Evidence：请求 `gpt-6-sol/medium` 的 turn 有 provider 响应但状态 `failed`、无 usage/文本/工具调用；请求 `gpt-5.6-terra/medium` 的 turn 状态 `completed`，输出极小 JSON 探针、usage 11911 tokens、无工具调用或 reroute。二者的成本金额均不可用，均未触发交易副作用。这证明所测本机 Codex provider 对 Terra 此刻能完成一轮受限无头调用；不能把一次连接性成功当作新 Main workload 的资格、版本化输出契约评测或 ACTIVE binding，也不能把 Sol 失败概括为永久不可用。见 [`provider-probe`](../evidence/arch-001/provider-probe-2026-10-13.json) 与 [`provider-catalog-probe`](../evidence/arch-001/provider-catalog-probe-2026-10-13.json)。

[`local-inventory`](../evidence/arch-001/local-inventory-2026-10-13.json) 只读记录当前 launchd 启动的是旧 Grok simulation 脚本，数据库迁移为 `0026_grok_007_stop_fence`；所查 `fao.agent_task`、`decision_episode`、`decision_journal` 与通用 `outbox` 各为 0 行，旧 `grok_operator_command/outbox` 各为 303 行，`grok_simulation_decision` 为 18 行。仅查选定 `fao` 表，未据此推断 `agent_checkpoint` 全局为空或历史无离线 Agent 调用。该服务进程未带 OPENAI/XAI/GROK API key 环境变量；Codex ChatGPT session 是另一认证机制，不能由这些变量缺失推断无法调用。账户元数据/配置与探针均未显示任何产品 Main activation。

## 4. 后续最小接口冻结

[schema](../schemas/architecture-restoration-v1.json) 是后续任务的**拟接线记录**，当前没有任何服务按它发记录。它定义三种互斥记录：`SHADOW_DECISION` 必须关联 Trigger、交易日、账户+决策范围、PIT context artifact 及质量、真实 Main trace、确切 profile/activation/prompt/tool/schema、`TRADE/NO_TRADE/DEFER`，且 `side_effects=[]`；`DELIVERY_STATUS` 仅在可核验证据存在时提升至 `PROVIDER_ACK/USER_READ`；`PRODUCER_BINDING` 的稳定唯一键是 `(account_id, decision_scope)`，`config_version + generation + fence + producer_id` 是该绑定的值，换配置不能制造第二个 writer。Schema 是记录形状约束，不实现数据库唯一性、单调围栏、运行时模型资格或真正的 provider receipt。

ARCH-002 接口按依赖顺序：日历/行情/账户事件源→去重 Trigger 与 PIT 引用→`AutonomyWorkflowOrchestrator`/Postgres repository→已资格且 SHADOW ACTIVE 的 Main provider 调用→真实 trace 与 `NO_TRADE/DEFER`/shadow plan→持久摘要 outbox。heartbeat 只恢复租约/发现漏事件，不能每次调用模型；provider 不可用则显式 `DEFER`，不能以 fixture 冒充现场调用。Shadow route 不得调用 `accept_proposal`、owner order/fill/ledger 或旧 Bot proposal 命令。ARCH-007 才可设计原子唯一生产者切换；ARCH-001 不启用它。

通知状态含义固定为：`RECORDED` = durable outbox 已提交；`ATTEMPTED` = 适配器尝试；`SENT` = 本机适配器返回成功；`PROVIDER_ACK` = 可关联的提供方确认；`USER_READ` = 真实已读回执。旧 `fao.outbox.delivery_state='DELIVERED'` 是本机 adapter 成功 (`durable.py:984-1011`)，最多映射为 `SENT`，不能推断已读。`fao.grok_operator_outbox` 仅是可查询结果表。若最终只有 Bot polling，`SENT` 必须定义为 Bot 已成功读取并确认具体 outbox ID，轮询间隔与去重另外证实；没有这条链则维持 `RECORDED`/`UNVERIFIED`。

## 5. 依赖与复核边界

当前可用的是旧 Bot 主导模拟路径，且已有真实离线模型 runner。恢复内部 Main 所缺的是产品触发器、资格与 ACTIVE shadow profile、版本化模型边界、真实运行 trace、与旧 proposal route 隔离的只读输出。ARCH-002 在 provider/profile 门槛不足时保持阻塞，不能因本审计“发现适配器”而启动。完整 TradePlan/止损转译、专家图、复盘联动、通知 transport 与单一生产者切换分别属于 ARCH-003..007。`tqsdk_owner_gate.py:116-146` 明确用固定 `OwnerPlanPolicy.stop_ticks=2` 覆盖草案中的结构止损语义；ARCH-004 必须保存 requested 与 resolved/rejected 差异，不能继续无说明改写。

复现：`rg -n -e 'WorkflowOrchestrator' -e 'BoundedAutonomyCycle' -e 'CodexAppServerProvider' -e 'OpenAIResponsesProvider' -e 'OperatorProcessor' -e 'SimulationRuntime' scripts src/futures_agent_os`；`uv run pytest -q tests/contract/test_arch_001_interface_contract.py`。证据记录见 [`source-audit-2026-10-13.json`](../evidence/arch-001/source-audit-2026-10-13.json)。
