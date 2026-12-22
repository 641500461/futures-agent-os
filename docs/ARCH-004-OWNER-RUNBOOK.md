# ARCH-004 完整计划的隔离 owner 入口

本入口仅用于 `fao_arch004_shadow_*` 命名的 disposable PostgreSQL。生产服务、Bot、既有账户、授权范围与启动配置不变；真实订单路由不存在。生产切换属于 ARCH-007，真实模型自然交易候选及现场完整闭环属于 ARCH-008。本任务机制验收使用明确标注的 synthetic 行情与专家产物，调用实际 canonical owner，不冒充真实模型调用或真实市场成交。

## 版本化提交与完整计划阶段

`decision/full_trade_intent.py::FullTradeIntent` 是 `arch-full-trade-intent/1` 有界协议。策略/Main 应在 ARCH-003 候选后形成这一完整阶段，包含 canonical `TradePlan`、绝对结构 stop、入场方式与允许价格区间、目标金额风险、原拟数量上限、可选止盈/时间退出、失效谓词及三份独立评审引用。原计划保留 thesis、invalidation、PIT evidence、snapshot、有效期和版本。`payload()` 产生 JSON，`hydrate()` 拒绝缺项、附加字段及不支持的协议版本。`IsolatedPlanRuntime.submit_payload(request_key, payload, now=...)` 是实际可调用的模型/工具输出提交端口。

ARCH-003 的 `strategy_intent`/`candidate_ready` 本身仍是研究候选，不能提交执行；缺完整阶段时 `submit_payload` 返回 `DEFER/FULL_PLAN_PHASE_REQUIRED`。这是公开的有界新增阶段，不把旧自然语言 stop 自动解释为价格，也不伪造完整产物。负责该阶段的 Strategy/Main runner 使用本协议 JSON 输出；随后独立 Critic、Portfolio、Risk runner 对确切完整 subject 输出 `arch-full-plan-review/1`，经 `record_full_plan_review` 注册；全部具备后才能提交 owner。没有完整输出或评审时继续 DEFER，不调用任何下单 fallback。

`agent_orchestration/full_plan_reviews.py` 提供具体持久产物端口。每份评审带 role、完整经济 `subject_sha256`、plan hash、源 facts、独立 producer run、model/effort/prompt、时间、verdict、severity 和 unresolved。三角色必须来自三个 producer；只有当前、来源匹配的 PASS 且没有 HIGH/未解决异议才可进入授权。`review_subject` 覆盖入场 band、目标风险、退出和谓词；修改这些字段必须重做评审和计划版本。引用本身不进入 subject，避免循环哈希。额外 verifier 只能进一步收紧，不能替换持久必需门禁。评审位于 Agent schema，不能改变交易状态。

## 具体应用组合与顺序

ARCH-008 的策略数据解耦不会降低本节 owner 门禁。对新数据契约候选，完整计划协调器从自己注入的已安装 execution policy 重算精确binding对应的资料判定、policy hash及必需专家/产物集合，不接受候选自行声称“无需研究/无需数据”。仅不依赖的后台 Regime/Research 缺口可以保留为非阻断结果；Strategy、独立Critic、Portfolio、Risk及注册模式要求的Advisor仍必需，完整经济subject的三份独立评审仍逐项核验。资料足够仅允许继续形成候选，当前执行Q4≤30秒、账户/规则/风险/授权/并发与保护事实仍在提交时重取，研究输入允许的90秒年龄不是执行准入。

在可信 owner 进程配置 `CanonicalExecutionFactsReader(market_reader=..., mandate=..., binding=..., constitution=..., qualified_run_versions=...)`。`market_reader(connection, now)` 接现有 owner 的最新合格 `MarketSnapshot` 读取端口，不调用 LLM。Reader 在事务内重查当前 SQL Mandate、Mode、Risk Budget Authority、Health Permit；版本/hash 或状态漂移立即 DEFER，需安装匹配的治理配置后另发新版本计划。账户和待执行暴露由 `PersistentSimulation` 在同一锁下读取。限定 qualification 集来自 owner 的治理配置，不能由计划扩大。Reader 保留 Q4、规则、日历和 30 秒新鲜度门禁。

```python
reader = CanonicalExecutionFactsReader(
    market_reader=owner_latest_q4,
    mandate=governed_mandate,
    binding=governed_binding,
    constitution=governed_risk_constitution,
    qualified_run_versions=governed_qualified_versions,
)
runtime = IsolatedPlanRuntime(disposable_engine, read_facts=reader)
result = runtime.submit_payload(stable_request_key, complete_intent_json, now=owner_clock())
```

这是应用组合示意，所列 governed 对象和 Q4 port 必须由现有 owner 配置提供，不能从 Agent JSON 加载。验收测试提供完整可运行的隔离组合与真实 SQL 注册步骤，无需生产迁移或生产配置。

顺序为 stop/control 锁 → canonical account 锁 → 请求幂等读回 → 重取执行 facts → 完整评审 → 原请求 preflight → 价格/绝对 stop/整数 lot 与预算解析 → 对解析后的版本重新 preflight → `SubmitTradePlanService._submit_durable` 的 sizing、reservation、final receipt、Risk Constitution 与一次消费 → `PersistentSimulation.accept_proposal` 读取已完成的确切 canonical submission → 以同一 Order ID / ExecutionPlan ID 写模拟执行投影。解析后的计划 hash/数量变化必须重新获授权，原 preliminary basis 不预留、不消费预算。

`PersistentSimulation` 没有第二套完整计划授权：无法在 canonical repository 读回对应 plan/version/hash/order 时拒绝完整计划；保留旧候选/Bot 路由供既有服务使用，未自动切换生产者。canonical reservation 使用实际 multiplier、规则初始 margin ratio；旧默认 multiplier=1 的契约保持兼容。模拟 owner 再验账户、并发、规则、范围、预算与现金。任一后续失败通过 savepoint 回滚整条新授权和模拟订单，仅记录 REJECT/DEFER；进程异常导致整个事务回滚，重启可重试。

`fao.arch_trade_intent` 保存完整 requested、resolved/rejected、理由、新 facts 及 canonical basis/reservation/receipt/risk/protection/execution JSON。原研究 refs 和原拟价格不被执行快照覆盖。模拟订单保存 canonical execution_plan_id，重启恢复不重造；订单 → fill → ledger 具有实际外键/标识谱系。同 plan/version 不同 request key 只登记同一结果别名；任何完整内容变化必须改 plan version，不能用另一个 key 绕过。

仅支持 `MARKET_WITHIN_BAND` 与 `ABSOLUTE_PRICE`。方向、tick、limits、当前入场/退出和可表达性不合格时明确 REJECT/DEFER。不会把结构止损变成默认 2 tick。后续 Q4 入场还检查 band、止损距离及 `min(requested target risk, requested max_loss, resolved approved loss, constitution, account cap)`，gap 不可扩大获准风险，必要时取消订单。

## 保护与 Thesis Watch

`runtime.market_event(snapshot, now=...)` 先在独立事务提交现有确定性撮合、止损、止盈/时间退出、账本，再处理 P2 watcher；没有模型/通知调用阻塞硬保护。现有控制暂停只阻断新开仓，有仓保护继续。`runtime.clock_event(snapshot, now=..., event_ref=...)` 与市场事件都评估 versioned Thesis predicate，首版可表达 `bid/ask/mid/elapsed_seconds` 的 LT/LTE/GT/GTE/EQ；不支持的谓词在计划准入时 DEFER。

Watcher 只产生带 source facts、`expected_position_version` 的 Decision `RiskReductionRequest`。语义 Agent 可通过独立 `runtime.submit_reduction` 提交同样的标准请求，不得改订单。`accounting_settlement/persistent_reduction.py` 读取真实持仓，复用 Execution `ProtectionValidator` 验证版本、单调数量和 stop，补充 tick/限价、未来时间、no-op、pending reduction 和幂等校验；只有 VALIDATED 才生成 `ProtectiveRiskAction`，更新 owner 所有的 stop/减仓目标及版本。数量下降的 VALIDATED 请求还会在同事务取消该 lot 源 OPEN 的未成交余量并保存 cancel_reason/request 引用；硬 stop、止盈和时间退出也在撮合前取消源 OPEN 余量，避免先退出后原计划又补开。canonical reservation 已 CONSUMED，没有悬挂的 HELD 可释放；模拟未成交保证金按 CANCELLED 状态立即移出 pending 计算，已经成交的持仓保证金仍随真实退出释放。它不在请求时制造 Fill，后续新鲜 Q4 才由现有撮合/账本执行；关闭订单的 `reduction_request_key` 回链请求及验证 action。重复事件/命令不重复动作，旧版本与放宽风险请求拒绝，LLM/Bot 不可用不撤销硬保护。

## 可复现验收

创建新 disposable DB，设置 `FAO_DATABASE_URL` 为该库后执行迁移；不要对任何现有业务库执行这些命令。测试会清理该隔离库里的模拟测试事实。当前推荐库为 `fao_arch004_shadow_20261028_impl`。

```sh
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch004_shadow_20261028_impl?host=/tmp' .venv/bin/alembic upgrade head
FAO_ARCH004_EVIDENCE_DIR='evidence/arch-004/2026-10-28' FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch004_shadow_20261028_impl?host=/tmp' .venv/bin/pytest tests/integration/test_arch_004_plan_owner_postgresql.py
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch004_shadow_20261028_impl?host=/tmp' .venv/bin/pytest tests/integration/test_grok_002_simulation_postgresql.py tests/integration/test_v0_014_autonomy_postgresql.py
```

27 项定向用例证明 canonical owner/账本、完整 JSON/持久评审、当前 SQL 源重取、绝对 stop、金额/保证金、failure/rollback、精确重复与并发、crash/restart、持仓版本竞态、暂停有仓保护、市场/时钟 Thesis、risk gap 取消、TP/time 退出及四手部分入场后的 Thesis/stop/TP/time 原子余量取消。`arch004_market_fixture.py` 为满足 SQL 真实权威时钟构造当前时点合成日历/规则/行情，清楚标为 synthetic，不是真实交易日历或当日市场数据。`canonical-owner-chain.json` 为实际执行后直接读回的 complete requested/resolved → canonical authority → order/fill/ledger 样本；测试成功不代表真实模型自然交易或经济绩效。

开发模型 GPT-6.1 Sol/medium；独立复核另有独立身份同档记录。产品 Main 模型仍为 GPT-6.1 Sol/low；本测试中的专家产物明确 `SYNTHETIC_NO_MODEL_CALL/NONE`。任务状态与独立验收以 ROADMAP、HANDOFF 和独立审查 Evidence 为准。
