# GROK-003 本机模拟服务

此服务只消费已授权、认证为 Q4 的 TqSdk 行情，并推进已存在的模拟账户、待成交订单及实际合约持仓保护；不连接真实下单路由，也不替 Bot 自动生成交易提案。

## 启动条件

1. 更新后的服务要求专用 PostgreSQL 数据库迁移至 `0026_grok_007_stop_fence`；通过操作者入口**显式初始化一次**固定模拟账户。服务启动不注资。生产库目前仍在 `0022`，不得直接用更新后的服务代码重启。
2. 检查 `.runtime/tqsdk-grant.json` 对所选品种同时授予模拟决策、模拟执行、原始留存，且在当前时点有效。提供完整合约规则和人工审阅过的日期化日历模板。
3. 模板生成的未来 30 天工作日仅是本地模拟假设。显式休市优先，节假日缺口应补人工配置；规则、身份、日历、行情任一门禁不通过时，不新增模拟成交。

前台启动示例（须先完成上述初始化）：

```sh
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp' \
  /Users/qiu/work/futures-agent-os/.venv/bin/python \
  /Users/qiu/work/futures-agent-os/scripts/run_grok_simulation_service.py \
  --symbols KQ.m@SHFE.ag KQ.m@SHFE.au \
  --credentials-file /Users/qiu/work/futures-agent-os/.runtime/tqsdk.toml \
  --grant-file /Users/qiu/work/futures-agent-os/.runtime/tqsdk-grant.json \
  --rule-file /Users/qiu/work/futures-agent-os/.runtime/tqsdk-rules-precious-metals.json \
  --calendar-template /Users/qiu/work/futures-agent-os/.runtime/tqsdk-calendar-precious-metals.json \
  --calendar-output /Users/qiu/work/futures-agent-os/.runtime/tqsdk-calendar-rolling.json \
  --root /Users/qiu/work/futures-agent-os/.runtime/grok-tq-data
```

`deploy/launchd/com.qiu.futures-agent-os.simulation.plist.example` 是专用 launchd 模板。安装前复制到 `~/Library/LaunchAgents/com.qiu.futures-agent-os.simulation.plist`，校对数据库、路径、品种授权和规则，再运行 `plutil -lint`。日常启停使用 `operator service start|stop`，状态用 `operator service status` 检查；直接执行 `launchctl bootout` 会绕过持久 stop fence 与 owner 确认，不作为新版服务的停止入口。旧 owner 升级到 `0026` 前的特殊停机顺序见下文。其他旧项目 Bot 和例程不受影响。

服务以 PostgreSQL advisory lock 限制单实例；启动时先核对固定账户、持仓保护和未完成订单。中断区间记录在 `fao.grok_simulation_outage`；在无新鲜合格行情期间保持已有持仓及保护意图，不写虚假成交。恢复后只消费真实后续行情并将行情游标与业务事实置于同一事务。按品种隔离捕获，一种行情断线不会阻断另一种品种的保护。进程运行记录在 `fao.grok_simulation_service`；操作者 JSON 状态接口在 `GROK-004` 提供。

### 已审阅合约规则的交易日切换

新版本服务每轮捕获前重新读取 `--rule-file`。同一实际合约可以有按交易日相接、互不重叠的完整规则；每个报价按交易日选定其规则，再执行价格上下限、Q2 和 Q4 门禁。更新文件时先审阅真实当日上下限和所有经济字段，保留旧规则原文、提高 `release_version`，写入临时文件后原子替换。版本回退、同版本内容变化、旧规则被改写、规则缺失或重叠都会阻断该轮捕获并记录中断；已有持仓保留保护意图，等待有合格真实后续行情和有效规则再推进。

开仓还要求当前规则允许当日平仓，且日历中存在可见、未被休市事实取消的下一交易日。若当前规则在该交易日前失效，必须在提案时已有独立批准、同一实际合约且允许平仓的下一交易日规则，否则拒绝开仓且不写订单或判断。旧的 `market-data capture` 命令和一次性 live simulation 脚本遇到同一实际合约的多日规则会拒绝采集，避免将某日规则误用于另一日。此门禁只覆盖紧邻的交易日，不能保证更久的持仓始终有新价格限制。每日上下限来源及跨更长持仓期的保护尚待治理；在此之前生产保持 close-only，不把今日价格限制延长到未来，也不从行情元数据自动批准规则。

### 动态每日限价（GROK-006 离线独立复核已通过，待生产现场验收）

`tqsdk-economic-daily-limit-release-v1` 把操作者审阅的保证金、手续费、交割、offset 等经济字段，与仅授权从同一实际合约报价批次采集当日上下限的政策分开。不能用今日上下限推算未来数值。首条通过 Q4 的报价将当日限价事实、来源 raw→normalized→Q4 谱系、稳定派生规则、行情消费位置和业务事实一起提交；重启读取首条不可变事实。相同品种后续报价若上下限冲突，该品种进入中断、撤销尚未完成的模拟开仓单，其他品种继续；冲突前已基于当时可见信息接受的提案无法预知未来报价。v1 静态完整规则路径保持兼容。

首版 v2 政策在服务热重读和有持仓重启时固定同一个政策 hash；新版本规则只能增补审阅过的经济版本，不能改写历史。启动核对实际合约的持久限价事实、倍数、未来平仓权限及政策覆盖。夜盘以日历解析的**交易日**为起点，之后至该合约已批准持仓期终点的**每个中间自然日**均须有经济规则和限价来源政策覆盖，包含周末与假期；缺口故意拒绝启动并记录中断。规则文件迁移、政策轮换和生产启用须另行复核。断线或没有合格行情时，止损意图仍持久，但不能保证市场中断期间成交。

10 月 8 日启用前须逐字段审阅当前确约经济规则。现有静态 v4 将 `new_open_forbidden_from` 与 `close_only_from` 均保守设为 9 月 29 日，以确保只可平仓；这两个日期不是真实交割限制的授权证据，不能仅将 `offset_rules.open_allowed` 改为 `true`。还须核对开仓/平仓/平今各自费率、真实交割日期、数量限制、保证金条件变化和未来保护期覆盖。10 月结算参数表不包含假期调整，10 月 12/16 日的调整值不能倒填为 10 月 8 日经济事实。首条实际合约合格 Q4 只提供当日限价事实，不替代经济字段审批。

### 浮亏日限额与授权隔离（GROK-006 离线复核已通过）

`0024` 增加同一业务事务中的不可变已消费 Q4 行情标记和账户权益标记，并按持久消费顺序选择最新报价。新开仓及待成交开仓单都用现金加持仓浮盈亏检查日亏；缺少完整、同交易日且新鲜的持仓报价时拒绝新增风险，继续消费行情和处理已有持仓保护。跨交易日只使用上一交易日最后完整权益作为日初基线；交易日缺口或后续未完成估值的报价使基线不可用时，维持只可降险。运行中的一个品种失去数据授权时，该品种记录中断，其他有效授权品种继续采集。启动时按品种检查授权、元数据、完整规则和日历；一个品种失败时保留中断，已通过检查的其他品种可继续。失败品种在当前进程中不会自动重新接纳；修复授权、元数据或规则后须受控重启，重新通过全部检查并消费新鲜 Q4，才会关闭中断。该启动隔离仅通过离线测试与独立复核，尚未生产部署。

### Bot 策略意图与归因（GROK-006 离线独立复核已通过）

`0025` 要求 Bot 的 `OPEN` 明确提交 `LONG`/`SHORT` 和受代码约束的 `grok-bot-discretionary-v1` 提案版本。owner 仍独立重算价格、手数、止损、保证金和风险，不让 Bot 直接创建订单。owner 入口也拒绝未带批准版本的方向草案，以及冒用该版本的旧候选。可选的 `research_baseline_ref` 只接受提案快照当时已登记、同一实际合约且保持研究专用的基线；它仅用于归因，不授予开仓或策略激活权限。决策记录方向、版本和可选基线，通过订单与成交关联到复盘上下文及冻结周报。迁移前的历史决策归因留空，不补造来源。本切片已通过离线独立复核，仍待生产现场验证。

## 运行手册（GROK-007）

以下命令均在 `/Users/qiu/work/futures-agent-os` 执行，并带生产前缀 `FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp'`。`operator service start|stop|restart` 会先核对 launchd plist 中的数据库（主机、端口、库名、用户）与调用方一致；指向测试库或合成演练库时直接返回 `SERVICE_DATABASE_MISMATCH`，不触碰 launchd；`status` 只报告 `bound_to_this_database`。服务进程每次处理 operator 收件箱时以子事务冻结日报（30 秒节流）；冻结出现任何异常只写一行 stderr 并在下次重试，不影响行情消费和持仓保护。

日常检查：

1. `operator service status`：launchd 是否加载、PID、`bound_to_this_database`，以及服务状态、心跳、最近行情、暂停、持仓和挂单事实。
2. `operator status` 与 `operator routine next`：服务是否 `RUNNING`、待办积压、`next_action`。
3. `operator report daily`：最新冻结日报；`live_reviews` 显示复盘是否已提交；`daily_report_work` 显示 Bot 是否已确认。

暂停与恢复：

- 只阻止新开仓提案：`printf '{}' | operator pause --request-id pause-<日期>-<序号> --input -`；恢复用 `operator resume`。暂停期间服务继续保护已有持仓。
- 停止进程：先 `pause`，用 `operator account status` 的 `pending_orders` 和 `operator account positions` 确认无挂单、无持仓，再 `operator service stop`。`0026` 在同一个 PostgreSQL 控制行锁下复核守卫并提交持久 stop fence；owner 的恢复和新开仓许可同锁串行，随后 owner 在处理待办和撤销未完成开仓单的事务中确认 fence。只有确认后才执行 `bootout`，并核实 launchd 已卸载。守卫不满足返回 `SERVICE_STOP_UNSAFE`；运行中的 owner 未确认返回 `SERVICE_STOP_UNACKNOWLEDGED`；卸载状态不确定返回 `SERVICE_STOP_UNVERIFIED`，均不视为停机成功。失败时 fence 留存，`resume` 和 `OPEN` 继续被拒绝；排障后可重试 `service stop`，或用 `service start` 确认进程运行后显式解除 fence。成功停止也保留 fence，直到受控 `service start` 确认新进程运行；之后仍需单独执行 `resume`。`bootout` 只卸载当前会话；plist 仍在 `~/Library/LaunchAgents`，下次登录会自动加载，需要长期停用时应由用户移走 plist。
- 启动进程：`operator service start`（未加载则 bootstrap，已加载未运行则 kickstart）。只在开市前或开市中启动；休市时启动可能因合约元数据缺 `last_price` 退出，由 KeepAlive 反复重启。

### 开市后安全重启（加载新日历模板或新版本代码）

休市期间不为加载配置重启。`.runtime/tqsdk-calendar-precious-metals.json` 已含中秋/国庆休市，但运行中的进程仍使用旧模板。

`0023`–`0026` 尚未部署生产，且新服务代码要求 `0026`。旧 owner 不认识 stop fence；生产升级须先维持暂停，核对空仓、无挂单和账户/账本，按旧流程停止旧 owner 并确认卸载，之后才迁移至 `0026_grok_007_stop_fence`。确认已审阅的规则、授权和日历后受控启动新 owner，并核对账户不变、行情游标及中断恢复。`0024` 对迁移时有仓账户清空旧现金日初基线；旧代码若继续运行并跨交易日，仍可能把现金重新作为基线，因此有仓时不能做旧进程长期运行的在线迁移。当前生产账户为空仓，但迁移前仍须重新核对。恢复新仓资格前须有新鲜 Q4 行情和适用的动态限价权限；若账户有仓，还须具备完整、同交易日、已消费的权益标记。休市期间无新鲜行情，不应据启动成功宣称交易现场验收。

升级前的 launchd 作业仍设置 `KeepAlive=true`，运行中的旧进程与磁盘上的新版代码、旧库 `0022` 暂时不一致。若旧进程意外退出，launchd 可能用新版代码反复拉起，而新版要求 `0026`。此时维持账户暂停，不将自动重启当成恢复成功；先核对空仓、无挂单，确认旧作业卸载，再按上段顺序迁移并在有合格行情的窗口受控启动。不得在 `0022` 上反复手动启动新版 owner。

开市后重启步骤：

1. 确认 `alembic current` 为 `0026`，已审阅的动态限价 release 适用；等待 `operator service status` 显示 `RUNNING`、心跳新鲜、最近合格行情在 120 秒内。
2. 核对 `operator account status`：记录 `pending_orders`（`WORKING` / `PARTIALLY_FILLED`）、账户现金，以及 `service status` 中的当前 PID 与 `last_quote_at`。
3. `operator service restart`。守卫不满足时返回 `SERVICE_RESTART_UNSAFE`（`SERVICE_NOT_RUNNING_ON_LIVE_QUOTES` / `HEARTBEAT_STALE` / `NO_FRESH_QUALIFIED_QUOTE`），不执行；满足时 `kickstart -k` 并确认新 PID。
4. 重启后确认：新 PID 心跳推进；`fao.grok_simulation_outage` 中 `SERVICE_RESTART_GAP` 已关闭；滚动日历输出包含休市日；账户现金与重启前一致；`operator routine next` 可正常返回。
5. 若重启后服务反复退出，先 `operator pause`，再查看 launchd stderr 日志；不要手动修改业务表。

### Bot 例程

专用 Bot 的例行周期目标为 5 分钟一次，每轮：`routine next` → 按 `next_action` 领取（`SERVICE_ATTENTION` 或 `IDLE` 时不领取）→ 处理 → `routine checkin`（带本轮 `state_digest` 与是否已通知）。只在 `notify_recommended=true` 时向用户推送。租约过期的待办会重新出现在 `routine next`；`episode_ready=false` 的复盘待办不挡日报，由 Bot 以 `tasks fail` 记录缺失原因。日报 15:30 冻结，例程日盘窗口延长到 15:50，保证积压复盘后仍有几轮处理日报；否则日报顺延到夜盘或次日。实际周期以 `routine next` 的 `cadence` 统计为准，现场验证前 `field_verified=false`。每周六 10:00 冻结一份策略对比；Bot 按 `CLAIM_STRATEGY_COMPARISON` 领取，用 `operator report weekly --week-ending <周六>` 读取并以相同的 `report_sha256` 确认。对比并列本周模拟结果、已复盘交易、实验指标和研究基线；新提案可按版本汇总，只有显式引用已登记研究基线的提案才具有基线归因，旧记录保持未归因。升级仍走 `lessons propose-upgrade` 和用户批准。
