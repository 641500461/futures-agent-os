# ARCH-008 完整交易日现场验收协议

当前范围覆盖（2026-11-12 用户再次明确）：本轮仅生猪 DCE.LH2701、铁矿石 DCE.I2701，共享范围 main-lh-i-simulation；仅评估该范围的判断、计划、交易、复盘、实验、后续消费、通知及恢复。下文 SHFE.AG 的账户、命令、日历和窗口是旧范围历史示例，不应继续直接用于本轮采样或阻断裁决；新采样使用实际双品种账户、配置、来源时段与交易日归属。白银报错及其旧通知积压不构成本轮阻断项，不安排默认修复。通用正确性及研究模拟边界继续适用，任务保持 IN_PROGRESS/PENDING；本次范围纠正不构成服务停启或交易操作。

双品种复盘恢复（2026-11-12）：`scripts/recover_legacy_pilot_reviews.py`默认回滚预览、`--apply`只追加来源可核对的遗留试验复盘，不写Main canonical交易/学习事实。正常pilot复盘线程轮询canonical和legacy来源，分别提交事务。`scripts/publish_lh_i_followup.py --source-report <本轮固定六轮来源JSON>`默认只读预览，显式`--apply`在既有本机研究授权下先提交冻结，再执行和提交资料充分性检查；NEED_MORE_DATA不是策略回测成功。普通Main读取保留原复盘事实/发布时间，以新容器加入后来研究的实际可用时间。实际用过的固定来源为`evidence/arch-008/2026-11-12/lh-i-learning/development-source-before-research.json`，勿用重导出的报告重新发明同一次冻结。

双品种启动用 TqSdk 的 `query_symbol_info` 直接读取固定合约目录。校验 exact contract、交易所、品种、交割月、未退市、到期日及规则的 tick/乘数/最小量后，仅创建合约身份映射。目录没有报价事件时间；仅记录读取完成时间。只有 SDK 目录查询明确超时才可尝试原有 ≤24 小时且未过期、与已批准规则一致的本机身份缓存；身份冲突不可回退，不能刷新旧来源时间。两条路径均不创建执行报价、当日价限或行情恢复证明。Q4、日历、动态价限及 owner 仍按原准入校验。

准备版本：2026-11-03。任务 `IN_PROGRESS`，准备已编制；正式观测 `NOT_STARTED`，现场验收 `PENDING`，就绪结论 `NEEDS_WINDOW_PREFLIGHT`。本协议不启动观测、演练、通知、服务或交易，不更改配置、生产者、授权、模型激活或日历。研究与本机模拟边界不变。

依据：[恢复设计 §3–5](../SYSTEM-ARCHITECTURE-RESTORATION-PLAN.md#3-产品契约与安全不变量)、[ARCH007 切换合同](ARCH007-PRODUCER-CUTOVER.md)、[事件与恢复合同](ARCH007-SOURCE-EVENT-RECOVERY.md)、[owner 事实合同](ARCH007-OWNER-RESEARCH-PROJECTION.md)、[通知合同](../ARCH-006-GROK-CHANNEL-RUNBOOK.md)、[学习合同](../ARCH-005-LEARNING-RUNBOOK.md)。机读表见 [session-template.json](../../evidence/arch-008/session-template.json)，准备检查见 [preparation.json](../../evidence/arch-008/preparation.json)。

当前执行补充（2026-11-03）：用户已授权开始只读观测；[session](../../evidence/arch-008/2026-11-03/session.json)与[有界采样器](../../evidence/arch-008/2026-11-03/collector.py)已建立。当前部分观测IN_PROGRESS、完整日正式NOT_STARTED；不追认已错过的11月3日phase。当前获得的官方交易时段/节假日旁证与原pin provenance分列；连续盘scheduler的pin保持原样，外部观测包络可额外覆盖官方集合竞价。开窗前仍复查现场、临时调整、数据与资格。既有观测授权覆盖下一合格窗口，不新增每日审批；故障演练仍未授权执行。下文准备时点叙述保留其历史性质。

## 1. 基线与尚未证明的事项

[ARCH007 最终验收](../../evidence/arch-007/2026-11-03/acceptance.json) 是带时点的历史基线，不是此刻读回：internal-main g11、稳定 account/scope、AG2612 一手/风险1000/12月1日 CST 截止，真实路由禁用；旧 Bot 研究例程暂停，专属 Bot futures-agent-os 只交互通知。不得把旧进程 PID、资格、余额、134 SENT 或既有成交当作新窗口事实。

历史限制仍须重新核实：空 hypothesis registry 为 `NEED_MORE_DATA`；真实 OHLCV/volume/OI 若策略要求而来源缺失，必须 `DEFER`。报价及中间价采样不能改名成交 K 线。完整现场自然计划、交易→平仓复盘→冻结实验→后续适用消费尚未证明。准备完成不代表技术阻断已消失；开窗时须验证日历、scope、版本资格/激活、授权、规则、行情、服务及数据能力。

## 2. 完整合格交易日的选择与冻结

使用 installed-runtime 中的 `calendar_file` 与 `calendar_sha256`，只读取既有 pinned dated release。不得调用滚动日历生成器或修改日历/运行配置来凑窗口。`due_calendar_events` 只读取精确 dated occurrence，默认三小时漏跑视窗不是完整日导出接口，也不是全日覆盖证明。

1. 在任何候选开始前，以完整 release 选取同 `SHFE.AG`、同 `trading_date` 的有效 revision：按 PIT 可见 provenance、supersedes 和显式 closures 解析。记录 release_version/hash、revision_ref/source_ref、published/acquired/event 时间、选择 cutoff、所有 session/phase 的原始 Asia/Shanghai 起止与 UTC 值。
2. 同一交易日的夜盘、跨午夜和日盘以日历原字段归属，不能按墙钟“今天”、周一至周五或下一个工作日推断。窗口 `[最早有效 session phase start, 最晚有效 session phase end)`，完整列出连续盘、集合竞价和休市间隔；关键采样覆盖每个连续盘的开始/中段/结束、午夜两侧及休市恢复。日报冻结 cutoff 单列，不用 15:30 或自然午夜替代窗口终点；后续夜盘若属于下一 trading_date，不能双计。
3. 检查来源性质。`tqsdk_calendar_roll.py` 的 `local-simulation:weekday-calendar-assumption-v1` 明确只是模拟 weekday 假设，不能仅凭它证明交易所完整合格日。须把实际交易所开闭市/节假日/特殊调整的已有可核验证据引用与 exact dated sessions 对照；缺来源、冲突、缺夜盘或不跨午夜则保持 `NEEDS_WINDOW_PREFLIGHT`，不伪造或新发布日历。若现有 pin 不覆盖，列阻断另行处理，不在本准备任务中更新 generation。
4. 所有适用 session 开始前已留基线并连续收集，才可宣布窗口开始。已错过最早 phase 的日子不能追认完整观测日；选下一份已验证完整 dated schedule。若窗口内版本、generation、授权或日历变化，保留原段与原因，重新判断完整性，不跨版本拼成一份未声明的成功证据。
5. 候选与正式开始时间目前均为 null。正式执行须另行确认范围及故障演练窗口；这不是逐日模拟授权续批。已有持续 Mandate/Mode 不因观测而新增每日批准、续期或自动扩大 scope。

## 3. 只读检查命令与原始证据

从仓库根目录运行；已有私密环境提供 `FAO_DATABASE_URL`，不要打印、提交或写入报告。输出路径放操作者指定的私密 evidence 目录，审核后仅提交脱敏必要字段。以下命令只在后续执行阶段采样，实施身份本次仅用 `--help` 与源码验证接口；统筹方另以强制只读事务取得 [02:28 CST准备快照](../../evidence/arch-008/preparation-readback.json)，该快照不证明完整就绪或正式观测。每次记录 UTC/CST 采样时点、命令、退出码、脱敏结果路径和限制；失败也留存。

```sh
.venv/bin/futures-agent-os operator status
.venv/bin/futures-agent-os operator service status
.venv/bin/futures-agent-os operator account status
.venv/bin/futures-agent-os operator account positions
.venv/bin/futures-agent-os operator market context
.venv/bin/futures-agent-os operator review pending
.venv/bin/futures-agent-os operator lessons query --instrument SHFE.AG2612
.venv/bin/python scripts/arch007_installed_channel.py status
```

填写模板中的 exact trading_date、aware cutoff、source_ref、fill_id 后再运行有参只读查询（尖括号为占位，不能原样执行）：

```text
.venv/bin/futures-agent-os operator market history --instrument SHFE.AG2612 --trading-date <TRADING_DATE> --as-of <AWARE_CUTOFF> --lookback-minutes 360 --max-records 200
.venv/bin/futures-agent-os operator report daily --trading-date <TRADING_DATE>
.venv/bin/futures-agent-os operator review context --fill-id <EXACT_FILL_ID>
.venv/bin/python scripts/arch007_installed_channel.py why --source-ref <EXACT_SOURCE_REF> --full
.venv/bin/python scripts/arch007_installed_channel.py report --trading-date <TRADING_DATE>
.venv/bin/python scripts/probe_arch007_owner_research.py --database-url "$FAO_DATABASE_URL" --installed-runtime /absolute/installed.json --output /absolute/private/owner-research.json
```

owner preview 仅在 active pinned phase 可用，失败不能更改时钟或日历来消除；它不调用模型、不造 trigger、不提交 owner，也不证明部署进程实际消费。历史 `last_admission_evaluation` 与当前意图 `NOT_EVALUATED/JIT_ON_COMPLETE_INTENT` 分开；研究 risk_status 不等于交易许可。

`market history` 最多200条/360分钟，channel `status` 最多200项，报告也有冻结 cutoff；这些输出都不能证明全窗口行情、全量待送或零丢失。补充 raw manifests、精确 run/artifact、完整作用域计数与分页/时间分片清单；不以截断列表推断全量。channel `sync/pull/ack/inbox/process/monitor/register`、operator claim/submit/pause/resume 和 service start/stop/restart 都是写操作，不属于只读采样。

需要完整 trace/实验链时，由既有 DB 只读连接在 `BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY` 内做 SELECT，结束 ROLLBACK。精确 run_id/episode_key/request_key 从源引用解析，绝不猜测，限制同 account/scope/instrument/window；不得 SELECT control stop_token 或无界导出私密配置。可复用已存在表：

| 事实 | 已存在源表 / 连接键 |
|---|---|
| 生产者独占、版本历史 | `fao.arch_producer_binding` / `fao.arch_producer_history`，稳定 account_id + decision_scope |
| 实际触发、工作流与专家 | `agent_checkpoint.v3_autonomy_workflow_run`、`agent_shadow.expert_trace`、`agent_shadow.artifact`，run_id；producer claim 的 DETERMINISTIC_PRODUCER_FENCE 不是 provider trace |
| 完整计划/独立审查/owner | `agent_shadow.full_plan_review`、`fao.arch_trade_intent`，artifact_ref/subject_sha256/plan_sha256/request_key/order_id |
| 交易与保护 | `fao.grok_simulation_order`、`fao.grok_simulation_fill`、`fao.grok_simulation_lot`、`fao.arch_risk_reduction`；订单/成交/持仓规范 ID 和 expected version；账本由 account/report 及对应 canonical 账本源对账 |
| 学习来源与冻结结果 | `fao.arch_learning_episode`、`fao.arch_learning_freeze`、`fao.arch_learning_result`、`agent_shadow.learning_work`，episode_key/result_ref |
| 通知及真实回执 | `fao.outbox`、`fao.outbox_delivery_attempt`、`fao.grok_channel_receipt`，outbox_id/attempt；channel why 的 exact source_ref |

表结构以迁移0027–0033及对应 owner/source 模块为准。读者权限不足是取证阻断，不能提权/改 schema 或改数据补证。

## 4. 保留与来源规则

**第一段行情到达即规划保全，不能等第七天以后。** 当前自动行情清理保留7×24小时；见 [MAINT-001](../../evidence/maint-001/retention-2026-10-22.json)。收集者在TTL前把窗口所需 RAW/NORMALIZED/Q4 manifests、对象及其递归引用复制至获准的独立证据存放区，核对可读性/manifest关联、记录最早样本到期与实际保全时间、用途授权及原路径，不停清理或改变生产保留策略。首次建议当天保全、收窗复核一次；故障调查或等待自然成交延续时每天补齐新增引用。未执行复制的当前保全状态为 `PENDING`。

保留事件/available/ingested/as_of/cutoff、来源许可、真实合约、交易日、数据/规则/日历/模型/prompt/tool/schema/策略/配置版本、generation、命令与引用。禁止输出凭据/stop token；未暴露模型 provider build metadata 记 `NOT_EXPOSED`。PIT未来泄漏、陈旧Q4、跨合约错配、纯确定性 trace 冒充模型、合成数据冒充现场均阻断对应子项。现有隔离测试与ARCH007现场只作历史机制证明，单独标 `HISTORICAL`/`ISOLATED_SYNTHETIC`，不计本窗口。

## 5. Acceptance 与证据矩阵

每格填 `PENDING/PASS/FAIL/BLOCKED`、精确 refs、实际时间与原因；禁止把 `NOT_STARTED`/缺样本当PASS。所有行当前 `PENDING`。

| ID | 子项与通过条件 | 最小可重建证据 |
|---|---|---|
| A01 | 一个完整合格交易日，日盘/夜盘/跨午夜覆盖 | §2完整 sessions/closures/provenance、起止基线、分段采样、缺口账；休市无行情与服务掉线分开 |
| A02 | 无人工提示自然驱动，heartbeat不逐次调用LLM | source/calendar occurrence→run_id→实际 Main provider trace；人工问答/采样与模型触发时间线分离 |
| A03 | 必需专家按需独立执行/显式合法跳过 | profile/prompt/tool/schema、输入PIT refs、budget/deadline、真实provider结果；异议/失败→DEFER，Main不冒名 |
| A04 | 计划→owner裁决完整 | requested/resolved/rejected、结构止损、独立Critic/Portfolio/Risk审查与subject匹配；新鲜事实、授权/sizing/reservation/final gate/Risk决定 |
| A05 | 自然模拟开仓、成交、保护与平仓 | order/fill/lot/保护版本/退出/费用/ledger及现金守恒；无无保护仓、无重复交易；不可用历史2单替代 |
| A06 | 平仓事实自动复盘且独立 | 同episode的Decision/Execution/Accounting源、TradeReview/Reflection、学习work租约与完成/重试 |
| A07 | 冻结假设→可复现实验 | 冻结在结果前；exact hypothesis/strategy/version/scope/horizon、数据/规则/成本/引擎/模型refs、工具结果/裁决；缺真实数据为NEED_MORE_DATA |
| A08 | 结果在后续适用判断实际消费 | result_ref→后续snapshot/provider trace/解释；匹配REJECT只约束适用候选，不同版本不误杀，不自动激活；仅结果落库不通过 |
| A09 | Bot离线自治与重连补送 | 计划中的离线起止、自然run与独立保护/账本、outbox/attempt/receipt精确ID；真实同Bot对话核验，重连不重复业务效果 |
| A10 | 关键通知/日报与问答准确 | 重大机会/TRADE/成交/退出/风险/实验/摘要逐项；NO_TRADE交易日聚合；cutoff与延迟、过期升级、剩余待送全量计数；why溯源 |
| A11 | 重启/恢复/幂等/跨夜 | §6现场安全演练证据 + 明确隔离回放分类；原run/lease/generation围栏、不把旧研究刷新成新交易；保护持续，缺口解释 |
| A12 | 全程领域权威/边界/独占成立 | sole producer、旧route/timer仍禁用、账户/风险/订单/账本真值与checkpoint分离；实盘禁用，scope/期限不扩大；不自动经验激活 |

无人值守 `NO_TRADE` 可在A01–A03等已具事实子项PASS；`DEFER` 如实记录原因，不冒称NO_TRADE质量或交易成功。无自然机会时A04–A08中缺现场正向链的行保持PENDING，A09/A11无仓时只证明空仓恢复，不能宣称有仓现场保护。整体持续 `IN_PROGRESS`；继续观察或取得用户明确授权的工程模拟机会后补证，且单列 `AUTHORIZED_ENGINEERING_SIMULATION`，不能称自然交易。隔离fill通过永远不能代替现场成交。没有收益/胜率承诺。

## 6. 故障演练计划（全部未执行）

**Bot离线/重连：** 后续明确演练窗口后，只让交互/通知通道暂不可用，不切断本机行情、数据库、Main、learning或确定性owner，不停既有保护。先记Bot/对话ID、当前待送全量及attempt、自然run、owner基线；在合格phase观察无人提示自然run和通知积压，记录用户手动消息为干预。重连仅恢复受支持delivery路径，真实同Bot pull/ACK留存exact-ID内容和receipt；对比入队、attempt、最高级别及剩余待送，重复投递不重复业务。不强行制造TRADE/告警；无相关事件则子项等待。

**受控重启：** 准备阶段不执行。后续先读当前持仓/挂单/保护/服务/producer和授权；优先选平账户且零挂单安全窗口，使用既有canonical暂停/guarded stop/start/restart及读回协议，保留stop fence，不能kill或直接launchctl绕过。即刻 `UNVERIFIED` 不是成功，须读回旧实例卸载、新PID/版本/独占性、fresh exact Q4、服务/租约/中断恢复与经济事实。恢复新OPEN必须走既有guard且另有执行授权，不因演练自行resume。若有仓且无法证明独立保护连续及有仓门禁，延期现场重启，在隔离库执行故障回放，明确其证明层级；不拿账户或仓位制造演练条件。

**跨夜/异常恢复回放：** 使用已有隔离测试与冻结输入/版本；仅专用一次性数据库，禁止生产URL。覆盖午夜交易日归属、漏事件、重复/过期租约、producer变化、stale intent、模型或通道失败时硬保护。若隔离库未获执行安排，保留NOT_STARTED；历史ARCH007结果只作参考。演练异常时保留所有证据，停止观测验收推进；按既有事故流程暂停新开仓、继续保护与账本，不恢复旧Bot writer、不自动放宽门禁。

通知只报告实际最高等级：RECORDED / ATTEMPTED / SENT；无提供方可核验ACK/读回，不得填PROVIDER_ACK/USER_READ。手动pull依赖人工时点，不能宣称固定无人值守交互延迟。

## 7. 下一执行清单与最终报告

1. 复制模板到新session文件，填写执行身份/模型/effort、baseline commit及dirty文件说明；正式开始前完成私密输出目录和TTL保全安排。
2. 逐项只读开窗预检；核实既有权限、exact pin provenance及完整session资格、当期数据许可/字段、当前唯一producer/激活/授权截止、service/owner/Q4，不满足则列BLOCKED，不启动观测。
3. 冻结session及采样计划，留起点状态，正式记录 `started_at` 才将 observation 改 `IN_PROGRESS`；不追认旧片段。
4. 按phase及午夜边界留证、解释全部缺口；采集自然决策/owner/学习/通知链，人工干预与工程事件另列；及时保全市场对象。
5. 仅在另行明确范围后执行安全故障演练；按实际结果逐格裁决，不强迫成交。
6. 结束完整窗口，冻结原始证据/作用域全量计数及经济对账；复盘/实验/后续消费未完成则继续PENDING。由未主导实施的指定独立身份复核，记录实际模型/effort与NOT_EXPOSED字段。
7. 最终给用户一份具体Episode及窗口报告：交易日与自然日边界、自然/人工触发、模型和owner分别决定什么、原拟/最终/拒绝参数、真实费用/结果、保护/恢复、学习影响、通知等级/延迟/剩余待送、未通过矩阵及下一动作。仅全部Acceptance有可重现Evidence且独立复核通过才更新ROADMAP/HANDOFF为COMPLETE。
