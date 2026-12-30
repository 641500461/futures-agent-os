# GROK-003 本机模拟服务

## 主 Agent 管理生猪与铁矿石

2026-11-11 15:26 起，服务启动命令已加 --main-config .runtime/maint004/installed.json。单一共享决策范围管理 LH2701/I2701，复用正常 Main 调度、独立专家和完整计划执行路径。旧盘口试验开仓通过 main-takeover.json 禁用，Main 模式不会调用该试验的提案逻辑。服务模型和采集/持仓保护分线程，行情端只发布合格 RAM 快照。

Main 角色采用第5版复盘提示，原白银第4版提示保持旧资格兼容。市场事件按明确时段及十分钟工作窗口触发。真实已关闭交易复盘会触发独立账户工作，允许休市研究，强制禁止由复盘工作提交交易。CanonicalReviewPublisher 单独事务生成原生复盘与反思，并保留待进一步研究的FREEZE状态；源工作范围从原始producer claim验证。正常新订单仍须完整Main计划和专家评审，当前有效行情重取和确定性风控。

主 Agent 的实际复盘判断见 evidence/maint-004/2026-11-11/main-takeover.md。下一开市的新鲜行情判断及Main来源新成交仍待自然现场观察。新执行原始来源记录于 fao.maint004_market_evidence，完整计划/订单事实沿用既有canonical表。原试点事件和历史复盘继续保留。

## 生猪与铁矿石共用模拟流程

2026-11-11 已接通实时试点。生猪 LH2701 与铁矿石 I2701 共用盘口观察、供应商交易日期与时段检查、行情质量校验、风控、持久化模拟订单、后续报价成交、保护退出和复盘。入口 scripts/run_live_event_pilot.py，服务 com.qiu.futures-agent-os.event-quote-pilot，试点独立数据库 fao_maint003_pilot。当前仅覆盖这两份实际合约。主力变化需要新合约规格资料。

每次观察在 RAM 里校验最近三次报价，普通报价不入行情库。分钟判断重复不交易/相同拒绝原因去重。有重要判断、订单、成交或持仓需要保护时，相关来源数据与账户变更在同一 SQL 事务保存。复盘包含原始/标准化/Q4来源、当时判断、模拟订单、成交、费用和账本引用。日限价首次源报价固定，后续同日变化暂缓。重启从已提交事件的 daily_source_quote 恢复每日源事实，执行报价仍需重新积累。

最初历史源报价遗漏已通过供应商 tickserial 中的对应报价找回，并逐一核对原 SHA256。仅保存两份精确匹配的 seed 文件，历史 tickserial 全流未落盘。持仓重启实际验证后继续消费新报价，无每日事实冲突。旧首轮副本 SQLite 仅保留历史检查，当前事件以 SQL 为准。

交易时段来自源报价，交易日期来自供应商发布的日历。新鲜夜盘报价结合下一已公布交易日归属，周末和节假日顺延已测试。日历不足两天时自动重新读取，缺资料时等待。休盘后不接受旧报价推进交易；午休期间继续保留已有模拟持仓，待开盘重新取得合格报价后推进保护。启动合约身份元数据允许使用24小时内的来源报价，执行报价依旧严格检查新鲜度；缺资料时launchd有界重试。夜盘自然现场运行尚待观察。

当前盘口挂单量差20%的条件只用于模拟接线试验，收益表现未验证。每份合约最多持有一手，账户100万元模拟资金。保证金统一15%，生猪所有开平手续费按成交额0.00020、铁矿石0.00010，是明确记录的保守试验假设。资料有效期和本机用途至12月11日。新增产品需要合约规格与适用策略资料，可以复用这套流程。

查看中文复盘：

```sh
.venv/bin/python scripts/review_live_event_pilot.py
```

Bot 使用的 installed overview 已增加独立试点最近判断和持仓；命令实际读回验证通过，Bot 的自然语言主动送达另按通道实际回执判断。现场记录见 evidence/maint-003/2026-11-11/live-verification.json 和 live-pilot-review.md。

## 行情压缩存储（MAINT-002，2026-11-10）

金银采集通过 LocalFileDataStore 的 packed_quotes 入口，把完整清单和原始内容逐条事务提交到行情根目录 quote-packs.sqlite3。每批最多 256 条或约 1 MiB 未压缩内容，随后 gzip 打包。未满批次也已可靠提交，进程中断可恢复。读取入口自动兼容压缩库与历史小文件，清单身份、来源、时点、内容 hash 和上游引用保持原合同。

已有 1,167,597 条记录已逐条迁移并核对，原小文件分配占用约 9.56 GB，压缩库分配占用约 0.537 GB。13:30 开盘后，金银新行情的压缩读取与实际 CONSUMED 快照已匹配，随后通过 canonical resume 恢复。完整证据见 evidence/maint-002/2026-11-10。

最近 7×24 小时保留策略同时覆盖两种存法，跟随引用保留上游。迁移沿用原物理发布时间，迁移时间不会延长旧记录保留期。每日原清理入口和作业继续使用。完整生产副本已验证清理及压缩库空间回收，实际生产仍按原定期清理时点执行。

批量迁移和清理持有行情根目录维护锁，期间正常读写会等待。大量旧文件迁移应安排维护时段，先通过 canonical operator 暂停并确认空仓零挂单。迁移工具 scripts/pack_grok_quote_data.py 默认预览，--apply 执行复制，--remove-source 在逐条持久提交并准确读回后回收原文件。回退版本需要保留双格式读取器，或先导出为旧格式。

下面保留原保留政策与历史回收记录。

## 行情保留期（MAINT-001）

操作者于 2026-10-22 指定 `.runtime/grok-tq-data` 滚动保留最近 7×24 小时行情。每次清理以运行时点减 7 天为截止，按日扫描意味着过期文件最多再等一个清理周期（休眠、关机或运行失败时延迟更长）。清理对象为过期 TqSdk RAW、NORMALIZED_PIT、Q4 窗口文件及其清单；最近窗口所需的上游清单与共享对象必须随引用保留，因此边界上少量旧样本可能超过 7 天。此政策不表示磁盘容量上限。

账户、订单、成交、账本、行情消费位置、每日限价事实、TradeReview、Reflection 及源事实仍在 PostgreSQL，行情清理不删除这些记录。复盘重建使用持久的决策/成交/账本及决策行情上下文；历史实验输入另存于 `datasets/mvp-r-001`。过期行情全文被回收后，不再承诺该窗口的逐文件原始数据重放；保留 hash 或复盘结论不能替代原始数据。

维护入口为 `scripts/prune_grok_quote_data.py`，默认仅预览，显式 `--apply` 才回收文件。定期作业模板为 `deploy/launchd/com.qiu.futures-agent-os.quote-retention.plist.example`，每日运行一次，独立于模拟 owner，无须重启模拟服务。实际部署及首次清理结果以 `evidence/maint-001/retention-2026-10-22.json` 为准，模板存在不代表已安装。

2026-10-23 已核验实际作业 `gui/501/com.qiu.futures-agent-os.quote-retention` 加载，三次回收完成、最新退出码 0，累计删除约 12.37GB 文件分配占用。最近截止为上海时间 2026-10-16 18:21；近期保留样本读取/hash 校验与数据库复盘/业务事实前后核验通过。此为已完成的现场记录，后续运行结果查询 `.runtime/quote-retention.stdout.log` 与 launchd 状态。

```sh
.venv/bin/python -u scripts/prune_grok_quote_data.py \
  --root /Users/qiu/work/futures-agent-os/.runtime/grok-tq-data --retention-days 7

.venv/bin/python -u scripts/prune_grok_quote_data.py \
  --root /Users/qiu/work/futures-agent-os/.runtime/grok-tq-data --retention-days 7 --apply
```

此服务只消费已授权、认证为 Q4 的 TqSdk 行情，并推进已存在的模拟账户、待成交订单及实际合约持仓保护；不连接真实下单路由，也不替 Bot 自动生成交易提案。

## 启动条件

1. 更新后的服务要求专用 PostgreSQL 数据库迁移至 `0026_grok_007_stop_fence`；通过操作者入口**显式初始化一次**固定模拟账户。服务启动不注资。生产库已于 2026-10-07 23:56 CST 迁至 `0026`；旧作业已卸载，新服务待合格行情及规则审阅后启动。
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

经济规则与限价来源政策按已审核交易日滚动续期，升版时必须保留旧经济版本及历史政策原文和 hash，不得改写已消费的每日限价事实。当前日与下一交易日可以分别携带已审阅的限价来源政策；新开仓需要两日各自的平仓经济规则和限价来源政策，但下一日的绝对涨跌停仍只能由下一日首条合格 Q4 报价产生。未来政策摘要纳入提案快照身份；启动时即使账户空仓，也核对已持久化的每日限价事实及其历史权限，缺失时按品种拒绝接纳。两日之间的工作日必须有显式休市记录，不能把未知日历当作假期。持仓重启按当前及下一实际交易日重新核对确约、乘数、持久来源和可平仓权限；续期缺失时该品种保持中断，拒绝新增风险，保留持仓及止损意图，等待审核规则和真实合格行情后受控重启。断线或没有合格行情时不产生保护成交。此轮换代码已获离线独立复核；每次生产经济规则及 OPEN 启用仍须单独审阅。

10 月 8 日日盘仅启用经过独立限定范围复核的动态 v5：账户暂停、空仓、无挂单，只可采集 Q4，`OPEN=false`；规则在 10 月 9 日交易日前失效。历史静态 v4 将 `new_open_forbidden_from` 与 `close_only_from` 保守设为 9 月 29 日，这不是交割限制的授权证据；不能仅翻转 `offset_rules.open_allowed`。恢复新仓资格前还须核对开仓/平仓/平今各自费率、真实交割日期、数量限制、保证金条件变化和下一交易日保护覆盖。10 月结算参数表不包含假期调整，10 月 12/16 日的调整值不能倒填为 10 月 8 日经济事实。首条实际合约合格 Q4 只提供当日限价事实，不替代经济字段审批。

10 月 8 日收盘后，用户为培养 Agent 判断能力明确允许将旧经济参数作为有来源标注的**本机模拟训练假设**。经独立复核的 v6 保留 v5 原文及当天 Q4 历史依据，10 月 9 日仅 AG2612 可逐提案、同时持仓最多 1 手模拟 OPEN；AU2612 和 10 月 12 日仍只可平仓。当前 `max_daily_open_quantity=1` 在 owner 按单次提案数量检查，不是累计日开仓 1 手；全部平仓后当天可能再次获批，仍受单笔损失、日亏和账户门禁。10 月 9/12 的绝对涨跌停必须由各日实际合约的新鲜 Q4 报价产生。v6 不是当前交易所所有经济参数的保证，10 月 12 日之后没有规则时继续拒绝新增风险；有持仓时须在越过保护日期前补审规则。现场部署、测试和边界见 `evidence/grok-006/p5-ag-training-rule-activation-2026-10-08.json`。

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

`0023`–`0026` 已于 2026-10-07 23:56 CST 在旧 owner 卸载后部署生产；现金/账本/订单/成交/持仓不变，账户仍暂停，新服务尚未启动。旧 owner 不认识 stop fence；本次历史停机采用暂停、空仓、无挂单和账户/账本复核，再卸载作业、确认无进程，最后迁移的顺序。确认已审阅的规则、授权和日历后受控启动新 owner，并核对账户不变、行情游标及中断恢复。`0024` 对迁移时有仓账户清空旧现金日初基线，本次账户为空仓。恢复新仓资格前须有新鲜 Q4 行情和适用的动态限价权限；若账户有仓，还须具备完整、同交易日、已消费的权益标记。休市期间无新鲜行情，不应据迁移成功宣称交易现场验收。

升级前的 launchd 作业设置 `KeepAlive=true`，曾存在旧进程、磁盘新版代码与旧库 `0022` 不一致的窗口；现在旧进程及 launchd 作业已卸载，库已是 `0026`。若重新登录使 plist 自动加载而行情/规则仍不合格，账户须保持暂停并按 `service status` 及日志诊断，不能把自动拉起当作恢复成功。只在有合格行情的窗口受控启动新版 owner。

开市后首次恢复与后续重启步骤：

1. 确认 `alembic current` 为 `0026`，账户仍暂停、空仓且无挂单；检查已审阅的规则、授权和日历文件。当前作业已卸载，先在开市窗口运行 `operator service start`，核对作业已加载、PID 存在及账户现金不变。启动本身不代表已有合格行情，也不恢复开仓权限。
2. 等待 `operator service status` 显示 `RUNNING`、心跳新鲜、最近合格行情在 120 秒内；再核对 `operator account status` 的 `pending_orders`、现金，以及当前 PID 与 `last_quote_at`。若没有新鲜行情，继续保持暂停，不执行重启验收或开仓。
3. 需要验证新版重启恢复时才运行 `operator service restart`。守卫不满足时返回 `SERVICE_RESTART_UNSAFE`（`SERVICE_NOT_RUNNING_ON_LIVE_QUOTES` / `HEARTBEAT_STALE` / `NO_FRESH_QUALIFIED_QUOTE`），不执行；满足时 `kickstart -k` 并确认新 PID。
4. 重启后确认：新 PID 心跳推进；`fao.grok_simulation_outage` 中 `SERVICE_RESTART_GAP` 已关闭；滚动日历输出包含休市日；账户现金与重启前一致；`operator routine next` 可正常返回。
5. 若启动或重启后服务反复退出，保持账户暂停并查看 launchd stderr 日志；不要手动修改业务表。

### Bot 例程

专用 Bot 的例行周期目标为 5 分钟一次，每轮：`routine next` → 按 `next_action` 领取（`SERVICE_ATTENTION` 或 `IDLE` 时不领取）→ 处理 → `routine checkin`（带本轮 `state_digest` 与是否已通知）。只在 `notify_recommended=true` 时向用户推送。租约过期的待办会重新出现在 `routine next`；`episode_ready=false` 的复盘待办不挡日报，由 Bot 以 `tasks fail` 记录缺失原因。日报 15:30 冻结，例程日盘窗口延长到 15:50，保证积压复盘后仍有几轮处理日报；否则日报顺延到夜盘或次日。实际周期以 `routine next` 的 `cadence` 统计为准，现场验证前 `field_verified=false`。每周六 10:00 冻结一份策略对比；Bot 按 `CLAIM_STRATEGY_COMPARISON` 领取，用 `operator report weekly --week-ending <周六>` 读取并以相同的 `report_sha256` 确认。对比并列本周模拟结果、已复盘交易、实验指标和研究基线；新提案可按版本汇总，只有显式引用已登记研究基线的提案才具有基线归因，旧记录保持未归因。升级仍走 `lessons propose-upgrade` 和用户批准。
