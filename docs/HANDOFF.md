# V5 当前状态

2026-10-05 `GROK-006` 复市规则缺口获独立 GPT-6 Sol/high 只读复核：授权有效、滚动日历含 10 月 8 日日盘和 10 月 9 日交易日夜盘，但旧静态 v4 到 10 月 1 日失效，且其交割限制日期 9 月 29 日是保守禁开占位，不可仅翻转 `open_allowed` 放行。当前没有动态 release；10 月 8 日确约的平今手续费、真实交割限制、数量限额及后续条件保证金仍须逐字段审阅。运行手册已补明确门禁，生产仍暂停、空仓、`0022`；Evidence 更新于 `evidence/grok-006/p5-october-authority-review-2026-10-04.json`。

2026-10-04 运行前置复核：生产 launchd `KeepAlive=true`、旧进程仍运行，磁盘新版代码要求 `0026` 而生产仍在 `0022`；旧进程若意外退出，自动拉起可能在旧库上失败。已在 `docs/GROK-SIMULATION-SERVICE.md` 补充暂停/空仓/无挂单核对、卸载旧作业、迁移后有合格行情时启动的恢复顺序。未主动停止旧服务或改变生产库。

2026-10-04 官方来源复核补充开市前规则缺口：上期所通知 10 月 8 日 08:55–09:00 集合竞价、当晚恢复夜盘；假期期间 AG2612 一般保证金 22%、黄金 18%，节后部分回调受首个非单边市交易日结算条件约束。10 月结算参数表明确不含假期调整；其中 AG2612 的 10 月 16 日、AU2612 的 10 月 12/16 日调整行不能反推 10 月 8 日当日全部经济参数。旧 v4 仍只可平仓且 10 月 1 日失效；未创建/启用新版 release，详见 `evidence/grok-006/p5-october-authority-review-2026-10-04.json`。

2026-10-04 生产只读快照的迁移预演已完成：一次性克隆保留原 PostgreSQL 对象所有权后，`0022→0026` 四步迁移通过；现金 100 万、已实现盈亏/费用 0、订单/成交/持仓/账本 0、历史决策 1 与命令 113 均与快照一致，旧决策新谱系列为空，暂停控制行的 stop fence 列为空。首次克隆省略所有者导致权限失败，重建克隆后解决；克隆和转储均已删除。生产数据库与服务未改动，当前静态规则仍阻止开仓；详见 `evidence/grok-006/p5-production-upgrade-dryrun-2026-10-04.json`。

2026-10-04 离线交付基线已固定在分支 `codex/grok-offline-closure` 的代码提交 `1fac187e49b270d33c4f6dee52d736bafeabfab6`：包含此前未跟踪的 GROK 迁移 `0012`–`0026`、代码、测试和运行文档；`.runtime` 凭据及数据仍被 Git 忽略。生产只读复核保持 `0022`、暂停、现金 100 万、空仓、无挂单。当前静态规则 v4 的 AG2612/AU2612 均只可平仓，最后适用区间止于 10 月 1 日；启用新仓前还缺当前合约经济参数、每日限价来源政策和日历覆盖的操作者审阅。配置指纹与检查结果见 `evidence/grok-007/offline-release-baseline-2026-10-04.json`。此基线只证明离线可复现，生产部署及现场验收仍待开市。

2026-10-04 `GROK-007` 停服务并发窗口离线修复获 GPT-6 Sol/high 独立复核 `ACCEPT`：`0026` 持久 stop fence 与 `resume`/`OPEN` 共用控制行锁，owner 处理在途命令、撤销未完成开仓单后确认，CLI 才卸载并核实 launchd；失败或状态不明均保留 fence，确认重新启动后才解除，账户仍保持暂停。双连接竞态、36 项定向测试、迁移往返和 `make check` 通过；复核侧 21 项测试及迁移往返通过。运行手册已改为 `operator service stop`，避免直接 `launchctl bootout` 绕过握手。生产仍为旧 owner/`0022`，未迁移或重启；开市现场验收仍缺，`GROK-007` 保持 `IN_PROGRESS`。Evidence：`evidence/grok-007/p6-stop-fence-offline-2026-10-04.json`。

2026-10-04 `GROK-006` Bot 策略意图与归因离线切片独立 GPT-6 Sol/high 复核 `ACCEPT`：`0025` 要求 `OPEN` 提交明确多空方向和受代码约束的 `grok-bot-discretionary-v1` 提案版本，owner 独立重算交易与风控；可选研究基线须在快照时点前登记、同实际合约、仅供研究归因。决策方向/版本/基线贯穿订单成交、复盘上下文与周报；旧记录保留空归因。首轮复核发现直接调用 owner 可提交无版本方向草案，已在 owner 两层入口封堵，并补无副作用反例；复核者在新隔离库重跑 61 项集成和 0025 往返迁移后接受。实现侧 71 项定向集成、合成已平仓演练及 `make check`（1145 contract、mypy 199）通过。生产未迁移/重启，真实 Bot 开平仓、复盘与实验现场验收仍缺，`GROK-006`/`GROK-007` 均 `IN_PROGRESS`。Evidence：`evidence/grok-006/p5-strategy-lineage-offline-2026-10-04.json`。

2026-10-04 `GROK-006` 启动隔离离线切片独立 GPT-6 Sol/high 复核 `ACCEPT`：启动时逐品种检查授权、元数据、严格规则及日历，失败品种保持可见中断和禁采，健康品种继续；动态持仓恢复权限逐合约核对。失败品种不会在同一进程自动重新接纳，须修复后受控重启。新增过期授权探针、严格规则投影与隔离库“故障品种中断保留→重启后新鲜 Q4 关闭中断”回归；`make check` 通过（1144 contract、20 property、mypy 199）；独立复核 15 项启动/采集合约通过。生产未迁移/重启，现场验收未完成，`GROK-006`/`GROK-007` 仍 `IN_PROGRESS`。Evidence：`evidence/grok-006/p5-equity-grant-offline-2026-10-03.json`。

2026-10-03 `GROK-006` 离线修复：新增 `0024` 已消费 Q4 行情与完整账户权益标记，新开仓和待成交开仓单以现金加浮盈亏检查日亏；跨日基线只取上一已证明交易日最后完整权益，缺少新鲜持仓标记时拒绝新增风险，已有保护继续。运行中某品种授权失效不再阻断其他品种采集。GPT-6 Sol/xhigh 实现权益切片、GPT-6 Sol/high 独立复核接受离线切片；实现侧 77 项相关集成和 `make check`（1137 contract）通过，复核侧独立库 33 项集成、9 项采集合约及 0024 往返迁移通过。启动阶段一个品种授权/元数据/规则失败仍可能使全服务退出，须继续修复。生产仍未迁移 0023/0024 或启用新代码；开市前不具备真实 Bot 交易现场验收。`GROK-006`/`GROK-007` 保持 `IN_PROGRESS`。Evidence：`evidence/grok-006/p5-equity-grant-offline-2026-10-03.json`。

2026-09-30 `GROK-006` 动态每日限价治理仅完成**离线实现与独立复核 ACCEPT**，仍 `IN_PROGRESS`。0023 在一次性库迁移；操作者审阅经济字段与授权 Tq 同批次实际合约报价采集当日限价分离，首条 Q4 限价事实和行情消费/成交同事务，后续同日行情与重启复用首条事实派生规则；冲突按品种中断并撤销未完成模拟开仓单。v1 静态路径默认兼容。夜盘恢复用日历交易日，持仓期覆盖保守检查每个中间自然日（含周末/假期），政策热重读与有仓重启不得悄悄替换历史权限。初次跨文件集成因新增首快照 FK 导致 30 个 fixture setup 失败，已修复旧 fixture 清理顺序，GROK 集成重跑 76/76；新增回滚重放后日限价定向 4/4；独立 reviewer 3/3 定向集成、49/49 contract 通过，结论仅涵盖离线切片。首轮 `make check` 的测试字面密码触发密钥扫描，改为非字面夹具后 coordinator 完整复跑通过（1136 contract、mypy 199）。实现与复核均 GPT-6 Sol、effort `NOT_EXPOSED`。Tq 限价随报价采集，非独立交易所生效时点；同日冲突会停该合约 Q4，断线期间止损不保证成交。生产 0023/v2 release 未部署，账户维持暂停、规则只可平仓；真实 Bot 提案、真实后续行情开平仓、复盘与实验现场证据仍缺。Evidence：`evidence/grok-006/p5-dynamic-daily-limits-offline-2026-09-29.json`。

2026-09-29 21:17 CST 专用 Bot 的 9/29 生产冻结日报已有真实无人值守领取、核对哈希、确认与签到（`claim-daily-20260929-2052`、`complete-daily-20260929-2052`、`routine-20260929-2052`），Grok Bot 会话与生产 work 回读一致，摘要前缀 `f9123546`。21:05 又有自动 IDLE 签到；`routine next` 现有 21 次签到，中位间隔约 495 秒、`field_verified=false`，仍不能称稳定 5 分钟。账户继续暂停，Bot 未提案或复盘；P6 仍 `IN_PROGRESS`。Evidence：`evidence/grok-007/p6-field-progress-2026-09-28.json`。

2026-09-29 21:09 CST 夜盘恢复（P5/P6 仍 `IN_PROGRESS`）：休市前 v3 仅覆盖 9/29 交易日，旧进程进入 `RECOVERING`。读取新鲜实际合约 AG2612/AU2612 的 9/30 当日限价候选，人工逐项核对并保留原有只可平仓经济规则，原子发布 release v4（v3 历史保留，两个合约仍禁止 OPEN）。一次 metadata 复核探针 15 秒超时，30 秒重试成功；严格 loader 验证 4 条日期化规则。账户暂停、空仓无挂单，使用 operator service stop/start 将 PID 51138→62704；21:09 状态 `RUNNING`，新夜盘真实 Q4 各消费 17 条，双品种采集空档和重启空档关闭，现金仍 1000000、订单/成交/账本 0。此为真实行情采集恢复，不计交易及 Bot 现场验收；动态每日限价与更长持仓期保护仍未完成，继续暂停且 close-only。Evidence：`evidence/grok-006/p5-rule-roll-field-2026-09-29.json`。

2026-09-29 午间 `GROK-006` 严格规则滚动修复已完成离线实现和独立复核 `ACCEPT`（仅此修复，不放行生产 OPEN）：同合约可发布不重叠的交易日规则，服务每轮重读完整 release、逐条行情按实际交易日选择规则；OPEN 须有当前与下一个有效交易日的同合约平仓保护规则，拒绝时无订单/判断副作用。旧单次采集入口遇多版本规则直接拒绝。GPT-6 Sol 实现 `make check` 通过（1129 contract），一次性库 GROK-002/003 集成 30/30 与定向 contract 34/34 通过；独立 GPT-6 Sol 复核 14 contract、5 次性库集成通过，测试库已删除，双方 effort 均 `NOT_EXPOSED`。只证明下一有效交易日，跨更久持仓必须持续预发布正确规则；每日真实限价来源仍待治理。生产 PID 51138 此时未重启，账户继续暂停、空仓，v3 close-only；仅可在已审阅当日/次日规则和新鲜行情的受控条件下部署，不能据此宣称 P5/P6 验收。Evidence：`evidence/grok-006/p5-rule-roll-blocker-2026-09-29.json`。

2026-09-29 专用 Bot 只读回核：Grok Bot 桌面专用「futures-agent-os 模拟」会话在 9 月 28 日 22:43 报告自动领取、匹配哈希并确认 9 月 28 日生产冻结日报（请求 `claim-daily-20260928-2242` / `complete-daily-20260928-2242` / `routine-20260928-2242`）；生产 `grok_operator_work` 回读终态 `COMPLETED`，报表摘要前缀 `c9676d3a`。9 月 29 日上午例程仍有签到，但 `routine next` 的 `field_verified=false`、中位间隔约 635 秒且存在长空档，不能称稳定 5 分钟；暂停期间研究不领。证据已追加 `evidence/grok-007/p6-field-progress-2026-09-28.json`。

2026-09-29 11:18 CST `GROK-006` 规则滚动复核（仍 `IN_PROGRESS`）：生产 PID 51138 继续消费 AG2612/AU2612 真实 Q4，上午截至核查各 1360/1366 条，账户暂停、空仓、零订单/成交/账本，现金 1000000。上期所 9 月结算参数表确认 AG2612 一般保证金 22%、一般交易手续费 0.05‰（0.00005）；收费表给白银基础费率 0.05‰，平今专属费率未单独证实。独立 GPT-6 Sol 复核 `REQUEST_CHANGES`：v3 规则仅覆盖 9 月 29 日交易日，若今天开仓跨到 9 月 30 日，内存规则失效会阻断 Q4 及已有持仓保护，且不能把今天限价简单延长到明天。继续维持只可平仓与暂停；实施跨交易日规则刷新与保护门禁，独立复核前不开放 OPEN。Evidence：`evidence/grok-006/p5-rule-roll-blocker-2026-09-29.json`。

2026-09-28 夜盘续进展（P5/P6 仍 `IN_PROGRESS`）：主连滚至 AG2612/AU2612 后，旧合约绑定使服务无法持续按 AG 消费。独立 GPT-6 Sol 只读复核建议 release v3：AG2612/AU2612 均先设只可平仓，待 AG2612 合约级手续费与交割限制核定再开放新仓；夜盘限价按实时 Tq 元数据更新，官方上期所 9/21 通知支持 AG2612 一般保证金 22%。按实际合约 `proposal context --instrument` 修复已实现，独立复核在补 AG/AU 交替、断线、恢复回归后 `ACCEPT`；一次性库 13 项定向集成、0022 迁移往返及运行角色只读 ACL、`make check` 1125 contract 通过，测试库已删除。生产于夜盘迁至 0022；暂停被 owner 处理、确认空仓无挂单后经 `operator service stop/start` 受控重启 PID 53225→51138。23:15 CST 新服务 RUNNING，重启空档关闭；23:31 CST 之后 AG2612/AU2612 各有 24/25 条真实 CONSUMED Q4 事件，按合约上下文各自存在。账户现金仍 1000000、订单/成交/账本仍 0，生产 OPEN/复盘仍未发生；暂停继续有效，P5/P6 不标完成。Evidence：`evidence/grok-006/p5-live-progress-2026-09-28.json`、`evidence/grok-007/p6-field-progress-2026-09-28.json`。实现 GPT-6 Sol、effort `NOT_EXPOSED`；独立复核精确模型/effort `NOT_EXPOSED`。

2026-09-28 开市现场进展（仍 `GROK-006`/`GROK-007` `IN_PROGRESS`）：用户要求继续后，生产库从 0020 迁到 0021，固定账户现金 1000000、订单/成交/账本 0 不变。旧 PID 42636 虽有心跳但报价停在 9 月 24 日；独立只读 Tq 探针证实 9 月 28 日 AG2610/AU2612 报价新鲜。暂停且核对空仓/无挂单后停止旧进程；首次启动因 AU 主连滚至 AU2612 而被旧规则绑定拒绝，本地规则更新为 AG2610/AU2612 版本 2，AU 暂设只可平仓。新 PID 40848 在 11:03 CST 恢复消费真实合格报价，旧 `SERVICE_RESTART_GAP` 与双品种采集空档关闭；滚动日历版本 3 含 10 个休市 closure。专用 Bot 已在生产库领取、核对哈希并确认 9 月 23 日首份日报，例行签到落库；其 5 分钟窗内例程已创建并在应用中核验，实际无人值守周期仍待观测。独立 GPT-6 Sol 复核发现 owner 忽略规则的禁开/只可平仓日期；11:07 CST 暂停新开仓，行情采集与保护继续。GPT-6 Sol 补 owner 门禁及 3 组隔离回归，19 项 P1 集成测试和 `make check` 通过；未主导修复的 GPT-6 Sol 独立复核 `ACCEPT`。11:14 CST 在新鲜报价下受控重启加载修复（PID 53225、重启空档关闭、现金不变），随后恢复提案资格；11:17 CST 两个品种各消费 428 条合格行情。Bot 例程指令也已恢复自主判断，明确不为验收强行交易，AU 仍只可平仓。尚无生产 OPEN、成交或复盘；详见 `evidence/grok-007/p6-field-progress-2026-09-28.json`。本段协调执行模型/effort 宿主未暴露，记 `NOT_EXPOSED`；复核/修复 GPT-6 Sol，effort `NOT_EXPOSED`。

11:24 CST 例程核查：专用 Bot 所建多 cron group 虽显示启用，但产品 `automation_status=never run`，预期 11:15/11:20 没有自动签到；不得把配置当作无人值守验收。Bot 已把同一例程改为产品 `Every 5 minutes`，指令用上海时间检查日/夜盘及周六窗口，窗外静默且不签到。待看到自动触发及生产 `routine checkin` 后再记录实际周期。未更改旧 Bot 例程。

11:27 CST Bot 的新 `Every 5 minutes` 例程第一次无人值守运行成功：领取并以匹配的报告摘要确认 9 月 24 日日报，`tasks.complete` 与 `routine.checkin` 均 `COMPLETED`，生产库回读一致。前后两次签到间隔 1190 秒包含首轮手动操作及先前失效配置，不能据此确认 300 秒稳定周期。Bot 之后报告其本机工具从约 11:31 起连接不到用户 Mac，14:04 暂停专用例程以避免空转；生产服务 PID 53225 在此期间仍运行并持续消费新鲜行情，账户空仓且无订单。14:41 Bot 只读重连到 `qius-mac.local`，成功读回本仓库的生产 `operator service status`，随后恢复专用例程；仍待再次无人值守签到和周对比确认。Evidence 同上。

14:49 CST 恢复后的专用 Bot 例程再次无人值守运行，领取并用匹配报告摘要确认 9 月 26 日每周策略对比，`tasks.complete`、`routine.checkin` 均 `COMPLETED` 且生产库回读一致。报告显示现金 1000000、成交/费用/实现盈亏 0，已登记研究基线仍为 `REJECT`/`REGISTERED_RESEARCH_ONLY`，`activation_allowed=false`。日报、周对比积压清空；后续真实研究判断按例程顺序进行。由于中间有本机连接空档，稳定 300 秒间隔仍未证明，P5/P6 保持 `IN_PROGRESS`。Evidence 同上。

14:54–14:57 CST 首轮无人值守研究：Bot 领取 AG2610 待办后，该快照已过期，且无品种参数的 `operator proposal context` 单例上下文切到了 AU2612（本地只可平仓）。Bot 正确用 `tasks.fail` 结束过期研究并签到，未提交提案或创造订单。发现研究待办按实际合约创建、上下文却只存全局最新一份的接口缺口，正在为 `proposal context` 增加按实际合约重查和隔离测试；生产服务与库维持原状。Evidence：`evidence/grok-006/p5-live-progress-2026-09-28.json`。

Cursor 原周对比复核子代理因连接失败未给出结论或运行测试；以下记录的是 Codex 独立复核、修复与重测结果。

2026-09-25 `GROK-007` 离线功能独立复核后修复：未参与 Cursor 实现的 GPT-6 Sol 执行身份先给出 `REQUEST_CHANGES`，发现超过 8 周/31 天的服务空档会漏掉每周/每日独立报告，并把旧事实合入后首份；周报超过 100 条时也未披露截断且复盘质量只统计前 100 条。随后同一 GPT-6 Sol 执行身份修复这三项，改为从最早未处理期次有界回补、无行情日可跳过、五类周报列表报告总数/显示数/截断标志且质量统计覆盖全部复盘。修复者在一次性库上 GROK-007 10 项和 `make check`（1125 contract）通过；未参与修复的本任务执行身份另在新建并删除的一次性库上复核 GROK 集成 64 项、GROK-007 10 项及 0021→0020→0021 迁移往返通过，结论 `ACCEPT`。两项复核/修复实际 reasoning effort 宿主未暴露，记为 `NOT_EXPOSED`。生产库仍为 0020，PID 42636 未重启；0021 迁移仍待用户确认。P5/P6 均保持 `IN_PROGRESS`。详见 `evidence/grok-007/p6-offline-2026-09-25.json`。

2026-09-25 实施顺序调整（用户授权）：上期所中秋/国庆休市期间，先做 `GROK-007`（P6）中不依赖真实开市的离线功能开发，`GROK-006`（P5）生产现场验收留待开市后补齐；两项都保持 `IN_PROGRESS`，不因此标记完成。“GROK-007 离线功能开发”只包括例行领取节奏、过期交易判断跳过、积压复盘/日报按序处理、日报、操作手册和启动/暂停入口，仅用新建一次性测试库验证。“GROK-006/007 真实现场验收”仍需开市后的真实 Bot OPEN、真实后续行情成交/平仓、真实交易复盘、一个假设完成实验、真实 Routine 周期与用户经 Bot 的启停查询，以及带新日历模板的安全重启恢复；隔离合成演练只证明链路可运行，不能替代这些验收。休市期间不为加载日历而重启服务。

2026-09-25 `GROK-007` 离线功能开发进展（仍 `IN_PROGRESS`）：新增迁移 `0020_grok_007_operations`、`adapters/grok_operations.py`（日报冻结与回补、领取排序、例程投影、服务守卫）、`adapters/grok_service_control.py`（launchd 控制与 plist 数据库绑定校验），扩展 operator CLI：`routine next|checkin`、`report daily [--trading-date|--preview]`、`service status|start|stop|restart`，`DAILY_REPORT` 待办须带冻结 `report_sha256` 才能完成。日报按上海 15:30 截止、仅在窗口内有已消费合格行情时冻结，休市/周末/中断折叠进下一份，不依赖日历模板。运行手册在 `docs/GROK-SIMULATION-SERVICE.md`，Bot 例程与启停入口在 `docs/GROK-BOT-SETUP.md` 和 Skill。独立子代理复核无阻断；已修复其 3 项重要问题（租约过期的复盘重新可领取、`episode_ready=false` 的复盘不再阻塞日报并由 Bot `tasks fail`、数据库身份比较加入端口并拒绝缺项 URL）和多项次要问题（暂停时不建议研究、调度子事务捕获全部异常、日报确认强制 summary、标记价年龄、launchctl 超时返回 JSON、状态正则按真实输出锚定顶层、手册措辞）。修复后在新一次性库上 GROK 集成 60 项通过、0020 往返迁移通过，库已删除；`make check` 通过（1124 contract、20 property、2 schema、1 unit）；修复本身未再经第二次独立复核。经用户同意，生产库已于 2026-09-25 02:57 CST 迁移到 `0020`，未重启服务：账户现金 1000000、订单/成交/账本 0、待办 68 行与迁移前一致，PID 42636 心跳继续，`service status` 显示 `bound_to_this_database=true`。运行中的旧进程不冻结日报；开市后按运行手册受控重启以加载新代码和新日历，首次调度会回补有已消费行情的交易日日报。尚未创建 Bot 例程。2026-09-25 后续：每周六 10:00 策略对比已实现（`0021_grok_007_weekly_comparison`、`operator report weekly`、`STRATEGY_COMPARISON`）。报告并列本周模拟结果、已复盘交易、实验指标和研究基线；现场提案无基线引用时写 `UNAVAILABLE_LIVE_PROPOSALS_CARRY_NO_BASELINE_REF`；`activation_allowed=false`。一次性库 `fao_grok007_weekly2_20260925` 上 GROK 集成 61 项、0021 往返迁移通过后已删除；`make check` 1125 contract。生产库仍为 0020，服务未重启。周对比独立复核未完成：子代理连接反复失败，没有结论。实现模型 Cursor Claude Opus 5.5，effort `NOT_EXPOSED`（宿主无 GPT-6，已记录偏离）。下次开市步骤与剩余现场验收见 `evidence/grok-007/p6-offline-2026-09-25.json`。

2026-09-24 22:30 CST `GROK-006`（P5）夜盘核查：上期所官方通知确认 9 月 24 日晚无夜盘，9 月 25–27 日中秋休市，9 月 28 日恢复日盘；只读 TqSdk 探针在 22:23 的 AG/AU 主连和实际合约报价仍停在 14:59:59，生产服务心跳正常、最后合格报价为 15:00，故没有夜盘行情或成交符合真实休市。发现本地滚动日历模板缺少节假日关闭项，已按官方通知为中秋及国庆添加 10 个 SHFE closure；内存滚动校验显示 9 月 25 日、10 月 1 日无交易日，9 月 28 日、10 月 8 日只有日盘。运行服务在启动时读取旧模板，本次休市未重启；待下一次有真实报价且元数据可用时安全重启以启用修正。现有行情新鲜度门禁阻止了任何虚构成交。`make check` 通过（1119 contract）；P5 仍为 `IN_PROGRESS`，P6 未开始。Evidence：`evidence/grok-006/p5-holiday-calendar-2026-09-24.json`。调查路由 GPT-6 Sol/xhigh，实际型号和 effort 未暴露，记为 `NOT_EXPOSED`；本机配置编辑执行模型/effort 亦为 `NOT_EXPOSED`。

2026-09-24 `GROK-006`（P5）隔离合成复盘演练已由真实专用 Grok Bot 完成：18:05–18:06 CST 在 `fao_grok_synthetic_rehearsal_20260924` 对合成 TradeEpisode 完成 `tasks.claim` 与 `review.submit`，两项均 `COMPLETED`。只读回读确认 TradeReview/Reflection 已持久化，关联 7 条不可变事实；Bot 明确脚本 OPEN/报价不是 Bot 决策，过程与结果评为 `POOR`、执行 `GOOD`、路径 `UNKNOWN`，未产生 lesson candidate。隔离账户现金 999968、2 fills、3 ledger；生产库仍为 0 orders/fills/ledger。真实 Bot 的合成复盘链已演练成功，但不构成生产现场验收或 P5 最终验收；仍需生产真实交易的 Bot 复盘，以及从该生产复盘提出的一个假设完成实验验证。已完成的官方 SHFE 历史实验 `REJECT` 不满足这项待办。Evidence：`evidence/grok-006/synthetic-rehearsal-2026-09-24.json`。独立 GPT-6 Sol/high 复核接受先前实现与风控修复（54 项 GROK 集成测试和 `make check` 通过），该复核早于 Bot 提交，不代表审查了 Bot 复盘；本次文档更新执行模型 GPT-6 Luna，effort medium。

2026-09-24 `GROK-006`（P5）合成复盘演练：经用户授权，只在新建隔离库 `fao_grok_synthetic_rehearsal_20260924`（迁移至 0019，数据库注释标记 `FAO SYNTHETIC REHEARSAL`）用新脚本 `scripts/run_grok_synthetic_rehearsal.py` 演练。未改动的 `SimulationRuntime`、operator 收件箱和生产 owner 风控宪法，在受控时钟下处理固定合成夹具（`synthetic`/`memory://v1-004`，`SHFE.AG2606`，2026-08-24）。脚本提案 `synthetic-rehearsal-open-1` 在 14:00:00.8Z 被接受，14:00:02Z 的后续报价以 6001 开仓，止损价 5999 触发保护平仓；已实现 −30、费用 2、现金 999968，TradeEpisode `ready`、7 条分源事实，生成 1 个 `TRADE_REVIEW` 待办。第二个新库重跑后业务值全部一致，只有派生自随机快照的 ID 不同。演练首轮发现真实缺陷：生产宪法设置了 `max_daily_drawdown`，owner 却没有向 `RiskEngine` 传 `daily_drawdown`，所以任何 OPEN 都会被拒。已改为传入与 owner 日亏损检查同口径的值，并新增回归测试（去掉修复失败、加上修复通过）。GROK 集成测试 53 项分文件通过，`make check` 通过（1119 contract）。生产库仍为 1 账户、0 订单/成交/账本，没有演练数据；独立复核结论 ACCEPT_WITH_NOTES；按复核意见把演练平仓买价改为向下取整，并补充“当日先亏损 47、再被 `max_daily_drawdown=40` 拒绝”的回归测试（上限放宽到 50 时不拒绝，确认拒因是日回撤），GROK-002 集成 16 项通过。经用户同意，17:26 CST 已重启生产服务（PID 77234→42636）使修复生效；只读回查心跳推进、收盘后为 `RECOVERING`，未写订单/成交/账本。演练处理循环已在隔离库运行，Bot 指令见 `docs/GROK-BOT-SETUP.md`；真实 Bot 尚未领取和提交复盘，本 Agent 没有代为提交。该演练不计入生产业绩或真实行情现场验收，P5 仍为 `IN_PROGRESS`，P6 未开始。执行者为 Cursor Claude Opus 5.5（宿主无 GPT-6，用户同意由本 Agent 完成；未使用 GPT-5.6），effort 为 `NOT_EXPOSED`。Evidence：`evidence/grok-006/synthetic-rehearsal-2026-09-24.json`。

2026-09-24 `GROK-006`（P5）生产行情恢复进展：13:30–15:00 CST 的真实 TqSdk `SHFE.AG2610` 与 `SHFE.AU2610` 各有 2886 条持久 `CONSUMED` 行情事件，单品种 observation/snapshot ID 各 2886 个，来源 `tqsdk:quote:v1`、原因 `QUALIFIED_EXECUTION_QUOTE`。AG 自 2026-09-23 21:04:31 CST 起的采集中断和服务重启空档均在 13:30 CST 后记录为关闭并绑定恢复快照；这是生产服务重启后真实后续行情恢复的现场证据。约 15:29 CST 只读回查服务心跳未过期、最近报价为 15:00:00.388927 CST，但收盘后状态为 `RECOVERING`，AG/AU 的新采集中断仍未关闭。固定账户仍是 2026-09-22 23:02:07 CST 创建的同一账户，初始/当前现金均为 1000000，已实现盈亏和费用均为 0，订单/成交/账本均为 0；没有真实 Bot 已平仓交易复盘。P5 保持 `IN_PROGRESS`，P6 未开始。现场只读 SQL 与限制见 `evidence/grok-006/p5-production-capture-2026-09-24.json`；本段文档执行模型为 GPT-6 Sol，effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-24 `GROK-006`（P5）仍为 `IN_PROGRESS`。复盘/反馈独立来源、候选与历史实验关联、确定性验证和建议路径已有实现；后续 GPT-6 Sol/xhigh 修复了五工具唯一性与四类 typed contract 校验、真实 replay 无回撤指标时无法通过的正向路径，并将样本外日收盘代理回撤与研究专用基线注册纳入 0019。独立 GPT-6 Sol/high 复核接受，报告 P5 27 项和采集 32 项测试通过（精确命令未记录）；`make check` 通过 1119 contract。官方 SHFE 历史实验保持 `REJECT`，基线仅为 `REGISTERED_RESEARCH_ONLY`，没有策略启用。11:17 CST 的 AG 三样本 Q4 来自自动删除目录的隔离探针；生产服务约 11:32 CST 仍为 `RECOVERING`，最近报价仍是 2026-09-23 13:04:30Z，当时重启后尚无新鲜生产快照；下午生产行情恢复见上段。生产库已迁移 0019，账户 1、订单 0、成交 0。真实 Bot 对已平仓模拟交易的复盘和最终 P5 验收未完成；P6 尚未开始。早期 P5 GPT-5.6 工作发生在 2026-09-23 用户覆盖要求前，之后开发及复核仅使用 GPT-6 Sol/Luna；采集执行器精确型号与 effort 为 `NOT_EXPOSED`。部分 Evidence：`evidence/grok-006/p5-progress-2026-09-24.json`。

2026-09-23 `GROK-005`（P4）已完成，`GROK-006`（P5）复盘与培养正在实施。专用「futures-agent-os 模拟」Bot 已创建，角色和仓库 Skill 明确新仓库、专用模拟库与确定性 owner 边界。真实 Bot 先遇到两次 `SNAPSHOT_UNAVAILABLE`，失败如实保留；旧待办过期过滤和新鲜报价重放误清快照缓存修复后，Bot 用新鲜 Q4 自主提交持久 `NO_TRADE`，提案/工作任务均 `COMPLETED`，数据库显示固定账户未重置、订单/成交/账本仍为 0。独立 GPT-6 Sol/high 复核两项现场修复，隔离 PostgreSQL 39 项和 `make check` 1095 contract 通过。Evidence：`evidence/grok-005/p4-real-bot-2026-09-23.json`。真实后续行情成交、Bot 交易复盘、日常例程与最终现场恢复验收仍待 P5–P6。

2026-09-23 `GROK-004`（P3）已完成，`GROK-005`（P4）新专用 Bot 接入正在实施。P3 提供版本化 JSON operator CLI、PostgreSQL 幂等命令/任务/outbox、按五分钟桶更新且随行情过期的研究待办、复盘待办与有效领取围栏；CLI 不直接改写账户或仓位。独立 GPT-6 Sol/high 复核接受，隔离 PostgreSQL 跨 P1–P3 38 项及 `make check` 1095 contract 通过。Evidence：`evidence/grok-004/p3-operator-2026-09-23.json`。本机 launchd 服务在 2026-09-23 10:14 CST 重启后仍保持固定账户、新鲜行情和 `RUNNING` 状态；真实新 Bot 判断、成交与复盘现场证据尚待 P4–P6。

2026-09-22 `GROK-003`（P2）已完成，`GROK-004`（P3）操作者接口正在实施。P2 新增单实例本机服务、持久中断区间、有限重连、Q4 后续行情消费、旧实际合约仓位保护、授权过期门禁和模拟日历滚动；独立 Sol/high 复核及隔离 PostgreSQL/契约 12 项通过，`make check` 1091 contract 全通过。Evidence：`evidence/grok-003/p2-service-2026-09-22.json`。真正持续行情、真实后续行情成交及新 Bot 现场证据仍待专用服务启动和 P6 验收。

2026-09-22 `GROK-002`（P1）已完成，`GROK-003`（P2）常驻服务正在实施。P1 使用隔离 PostgreSQL 事务化固定账户、订单、成交、实际合约持仓和账本；独立 `gpt-5.6-sol/high` 在修复截止时间、保证金与止损重算、部分成交、重复行情和断线后的过期订单后复核接受。14 项 PostgreSQL 集成、2 项乘数契约、迁移往返 8 项及 `make check`（1085 contract）通过；单进程完整集成受到本机 PostgreSQL 100 连接上限影响，其余文件分进程通过。Evidence：`evidence/grok-002/p1-persistent-simulation-2026-09-22.json`。真实连续行情、后续行情成交与新 Bot 接入仍待 P2–P6 验收。

2026-09-22 `GROK-001`（P0）已完成；`GROK-002`（P1）已启动，正在实现固定账户、持久模拟事实和提案后行情推进，尚未验收。用户要求按《Grok Bot × futures-agent-os 常驻模拟与持续培养实施文档》开始实施；计划已纳入 `docs/GROK-BOT-INTEGRATION-PLAN.md`，ROADMAP 已排入 `GROK-001` 至 `GROK-007` 串行工作包。用户取消原 `LOCAL-008` 的 RB/I/MA 逐品种重复现场验收；原任务保留未勾选并标记为被 `GROK-001` 取代，历史 Evidence 不改写。AG/AU 真实行情一次性演示证明采集、门禁与组件闭环，但脚本每次创建新账户，并从同次报价构造开/退行情条，不能计入常驻模拟成交或业绩。真实 Grok Bot `bro` 在用户 Mac 执行 `pwd` 与新仓库 README 的 `test -r` 均返回 0，后者输出 `READABLE`；`grok` CLI 是 Grok Build 而非 Grok Bot。现有 Codex 自动任务均已暂停且与三品种重复验收无关；Grok Bot 可见例程是旧项目筛选/持仓复核，不属于该验收，未修改。`make check` 因三份既有 `local-008` Evidence 的 secret scan 失败，独立 contract suite 另有 1 项固定授权日期过期失败，均见 `evidence/grok-001/p0-readiness-2026-09-22.json`。本次开发执行器为 Codex，精确模型与 reasoning effort 宿主未暴露，记录 `NOT_EXPOSED`。

2026-09-22 `LOCAL-008` 第二十八段进展：新增 `scripts/run_live_tq_simulation.py`，把实时 TqSdk capture、Q4 window、calendar/reference/rule resolution、MarketSnapshot、proposal-only Agent、owner 风控、本地模拟成交、保护、结算和复盘串成一条可执行命令。现场使用 `SHFE.ag2610` 和 `SHFE.au2610` 分别得到 `TRADE`、`SIMULATION_COMPLETED`、`SIMULATION_REVIEWED`，各写入 3 条 Journal，最终持仓均为 0；`execution_authority=false`。Evidence：`evidence/local-008/precious-metals-live-simulation-cycle-2026-09-22.json`。

2026-09-22 `LOCAL-008` 第二十七段进展：操作者要求不再等待 RB/I/MA 下一开市窗口，改用仍在 02:30 前夜盘交易的 SHFE.AG/AU 做真实采集验证。TqSdk 实时解析 `SHFE.ag2610`、`SHFE.au2610`；新增本机用途授权和 operator simulation rule release 后，15 秒 capture 接受 4 次更新，两个合约各形成 3 样本 `Q4_EXECUTION` 窗口并实际写入 `.runtime/tq-data`（112K）。Evidence：`evidence/local-008/precious-metals-live-capture-2026-09-22.json`。这已证明真实行情采集、不可变 RAW/NORMALIZED_PIT 留存和 Q4 质量认证链路可用；后续还需把窗口与 calendar/reference resolution 组装成 MarketSnapshot，再运行 Agent→owner→模拟成交→保护→结算→复盘。

2026-09-21 `LOCAL-008` 第二十六段进展：根据操作者明确的本机自用模拟授权，新增 `.runtime/tqsdk-grant.json`（不含凭据）及对应 Evidence；新增 RB/I/MA 的 operator simulation rule release 和周一至周五、21:00–23:00 夜盘归属下一交易日的 dated calendar release。真实 TqSdk 只读元数据再次解析 `SHFE.rb2701`、`DCE.i2701`、`CZCE.MA610`；带 grant/rule/calendar 的 `market-data readiness` 已返回 `READINESS_READY`，三品种均为 `decision_eligible=true`、`simulation_ready=true`、`execution_authority=false`。随后执行 8 秒 bounded capture，但当前没有新鲜行情窗口，命令 fail closed，未晋级 Q2/Q4、未创建订单。Evidence：`evidence/local-008/operator-readiness-ready-2026-09-21.json`。下一步只需在开市时段重新执行 capture，取得连续窗口后再运行真实行情驱动模拟周期；系统配置与门禁本身已连通。

2026-09-20 `LOCAL-008` 第二十五段进展：修复本地 `trial` 入口的 AG/CU 硬编码，新增显式 `--instrument` 参数，默认 `SHFE_RB_2701`，并用 `SHFE_RB_2701`、`DCE_I_2701`、`CZCE_MA_610` 三个品种分别完成完整模拟成交、保护、结算、复盘和 9 条 Decision Journal。定向测试 2 项和三品种 CLI 回归通过；完整 `make check` 通过（ruff、mypy、secret scan、health 等均通过）。这只证明确定性合成链路可按品种运行，不证明真实行情驱动 Agent 已放行；真实 TqSdk 行情仍按 grant、规则、日历和质量门禁单独放行。任务仍在进行，真实三品种行情驱动闭环证据尚未满足。

2026-09-20 `LOCAL-008` 第二十四段进展：离线 `market-data grant-check` 新增部分授权 fail-closed 契约；仅有 DCE.I 授权而请求 DCE.I + SHFE.RB 时，命令在读取凭据和建立 TqSdk 会话前返回 `TQSDK_GRANT_FAIL_CLOSED`、返回码 1，并明确 `SHFE.RB:requires_exactly_one_effective_capture_grant`，不会写入行情。定向 readiness 测试 10 项通过；完整 `make check` 通过（1081 contract、20 property、2 schema、1 unit；ruff、mypy、secret scan、health 通过）。Evidence：`evidence/local-008/grant-check-partial-2026-09-20.json`。`.runtime` 仍没有真实 grant/rule/calendar 文件，因此 SHFE.RB、DCE.I、CZCE.MA 的真实行情驱动模拟仍未放行；这不限制系统未来扩展到更多品种。任务继续 IN_PROGRESS；实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-19 `LOCAL-008` 第二十三段进展：新增离线 `market-data grant-check`。命令只读取 operator-reviewed grant JSON，不读取 TqSdk 凭据、不建立网络连接、不写行情；缺失或不完整 grant 返回 `TQSDK_GRANT_FAIL_CLOSED` 和返回码 1，并检查 SHFE.RB、DCE.I、CZCE.MA 各自恰好一个有效 grant 及 `SIMULATION_DECISION`、`SIMULATION_EXECUTION`、`LOCAL_RAW_RETENTION` 三项用途。完整 `make check` 通过（1081 contract、20 property、2 schema、1 unit；ruff、mypy、secret scan、health 通过）。Evidence：`evidence/local-008/grant-check-partial-2026-09-19.json`。`.runtime` 仍没有真实 grant/rule/calendar 文件，因此不改变三品种未放行状态，任务继续 IN_PROGRESS；实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-19 `LOCAL-008` 来源条款复核：只读抓取并记录信易科技公开免责声明和 TqSdk 技术文档（URL、抓取时间和 SHA-256），分别见 `evidence/local-008/tqsdk-public-disclaimer-2026-09-19.json` 与 `evidence/local-008/tqsdk-technical-docs-terms-gap-2026-09-19.json`。免责声明仅确认“授权用户在协议约定的服务期限内可以使用本软件及随本软件提供的服务”，技术文档只描述 API，不明确行情原始留存、模拟决策/模拟执行、本机保存或报告再分发权限，因此不能直接生成 source-use grant；任务继续要求操作者提供适用协议或供应商确认。

2026-09-19 `LOCAL-008` 第二十二段进展：新增 `run_tq_simulation_cycle` 单调用编排，将执行用途且已通过 Q4/reference/calendar 门禁的 `MarketSnapshot` 依次交给 proposal-only `TqQuoteStrategyAgent`、owner TradePlan 重算、RiskEngine、本地模拟成交/保护/结算和 `TradeReview`/`Reflection`/`DecisionJournal`。Agent 仍不能创建 Order，任何风险拒绝或 NO_TRADE 都在下游前收口；没有外部 connector。合成执行快照闭环、Q2/不合格快照前置拒绝和 NO_TRADE 无副作用反例均通过；完整 `make check` 通过（1080 contract、20 property、2 schema、1 unit；mypy 189 source files；secret scan/health 通过）。Evidence：`evidence/local-008/simulation-cycle-partial-2026-09-19.json`。真实 grant、RB/I/MA 完整规则/日历、真实 Q3/Q4 与三品种现场闭环仍未验收，任务继续 IN_PROGRESS；实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-19 `LOCAL-008` 第二十一段进展：新增受 source-use grant 保护的 bounded TqSdk quote-window capture 与 `market-data capture` CLI。CLI 先读取并校验 grant，再允许任何元数据/TqSdk 会话；无效 grant 的现场命令返回 `FAILED_CLOSED` 且未出现 TqSdk 连接日志。采集在构造 TqSdk 会话前要求逐品种同时具备 `SIMULATION_DECISION`、`SIMULATION_EXECUTION`、`LOCAL_RAW_RETENTION` 权利；实际合约锁定、时间单调性、同时间报价漂移和完整合约规则均在写盘前检查。通过后使用现有不可变 RAW/NORMALIZED_PIT 路径落盘 Q2，并逐实际合约执行 Q4 quote-window 认证。输出明确 `decision_eligible=false`、`execution_authority=false`，Q4 quote-window 仍需日期化 TradingCalendar 与 reference gate 才能组装 MarketSnapshot。合成 grant/rule 契约与无权利“连接前拒绝”反例通过；完整 `make check` 通过（1077 contract、20 property、2 schema、1 unit；mypy 189 source files；secret scan/health 通过）。Evidence：`evidence/local-008/capture-adapter-partial-2026-09-19.json`。真实供应商用途条款、三品种完整规则/日历、真实 Q3/Q4 和三品种 Agent→owner→模拟成交→保护→结算→复盘闭环仍未验收，任务继续 IN_PROGRESS；实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第二十段进展：真实只读 readiness 回归再次解析 `SHFE.rb2701`、`DCE.i2701`、`CZCE.MA610`，输出 `identity_ready=true`、`simulation_ready=false`、`decision_eligible=false`、`execution_authority=false`；未提供 grant/rule/calendar 文件，因此预期返回码为 1，未写入报价或订单。Evidence：`evidence/local-008/readiness-live-reconfirmation-2026-09-18.json`。任务继续 IN_PROGRESS。

2026-09-18 `LOCAL-008` 第十九段进展：readiness CLI 已接入 `--rule-file` + `--calendar-file` 成对输入；缺任一文件直接 fail closed，两个文件会在同一 `as_of` 下与 grant、实际 Instrument 和来源时点绑定。新增“只给一个文件”反例；全量 `make check` 通过（1074 contract、20 property、2 schema、1 unit；mypy 188 source files）。Evidence：`evidence/local-008/readiness-reference-inputs-partial-2026-09-18.json`。目前没有把任何真实规则/日历/条款文件放入 `.runtime`，因此真实三品种仍未放行；任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十八段进展：新增严格 `tqsdk-trading-calendar-release-v1` 装载器 `load_tq_trading_calendar`，要求 exact variety、日期化 schedule、session phase、revision/provenance；不按星期或自然日推导，未列日期保持 Failure。规则装载器、日历装载器和 `tqsdk_reference_gate` 现在可在外部证据补齐后按同一实际合约/`as_of` 组合验证。合成 DCE.I 日历成功/失败契约 6 项通过；全量 `make check` 通过（1073 contract、20 property、2 schema、1 unit；mypy 188 source files）。Evidence：`evidence/local-008/calendar-release-loader-partial-2026-09-18.json`。真实供应商规则、日历和用途条款仍未确认，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十七段进展：新增严格 `tqsdk-contract-rule-release-v1` 装载器 `load_tq_contract_rule_registry`，完整规则 JSON 必须一次提供乘数/物理单位、tick/报价单位、保证金、开平/平今手续费、涨跌停、时段、最后交易日、交割限制、限仓限量和 offset，并绑定 exact InstrumentRegistry。缺字段、float、单位错配、错误实际合约、重复合约或未来 provenance 均拒绝；不会创建 source grant、不会推导日历、不会产生订单。合成 DCE.I2701 成功与六类失败路径契约通过。Evidence：`evidence/local-008/rule-release-loader-partial-2026-09-18.json`。全量 `make check` 通过（1067 contract、20 property、2 schema、1 unit；mypy 187 source files）。真实规则值、供应商授权和日期化日历仍未发布，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十六段进展：新增 `tqsdk_reference_gate`，将一个 TqSdk 实际合约绑定到同一 `as_of` 的 exact `InstrumentRegistry`、完整 `ContractRuleRegistry` 和日期化 `TradingCalendar`；任一规则缺失、日历缺失/闭市、时点未来或身份不一致均返回稳定失败，不能由主连或字段拼接替代。新增分层升级函数，只有参考权威和来源 grant 同时通过时才把 `rules_eligible`/`decision_eligible` 升级；`execution_authority` 仍保持真实订单永久关闭。合成 DCE.I2701 成功/失败路径契约 8 项通过。Evidence：`evidence/local-008/reference-release-gate-partial-2026-09-18.json`。这只是权威绑定路径，不是供应商真实规则、日历或真实三品种闭环证据；任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十五段进展：readiness 契约扩展到 6 项，新增 CLI 使用有效 grant JSON 仍无法越过完整规则门禁的反例；证据摘要同步为 6 项定向测试。上一段真实复核和 `make check` 结果不变；任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十四段进展：补充 `docs/LOCAL-008-READINESS.md`，固定 readiness 命令用法、grant JSON 字段和 fail-closed 解释，明确登录凭据不能写入 grant 文件，且 grant 不能替代完整规则、日期化交易日历或 Q3/Q4。该文档只描述已实现的诊断入口，不宣称供应商条款已确认。上一段真实复核和 `make check` 结果不变；任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十三段进展：新增只读 `market-data readiness` 门禁命令和 `tqsdk_readiness` 适配器，按品种分别汇总 `identity_ready`、source-use grant 是否存在/生效、模拟用途是否授权、完整规则、决策资格和执行权限；支持可选的 operator-reviewed grant JSON，但没有 grant 时始终 fail closed。命令默认诊断 SHFE.RB、DCE.I、CZCE.MA，真实只读复核成功解析 `SHFE.rb2701`、`DCE.i2701`、`CZCE.MA610`，并明确 `identity_ready=true`、`source_use_grant_present=false`、`rules_eligible=false`、`decision_eligible=false`、`execution_authority=false`，八类规则缺口逐项列出。Evidence：`evidence/local-008/readiness-command-partial-2026-09-18.json`。新增 readiness 契约 4 项；定向测试、mypy、ruff 和 diff check 通过。该命令不写入行情、不调用订单接口，也不改变真实授权/规则/日历/三品种真实闭环仍未完成的状态；任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十二段进展：重新执行真实只读 `contract-probe` 与 `identity-probe`，SHFE.RB→`SHFE.rb2701`、DCE.I→`DCE.i2701`、CZCE.MA→`CZCE.MA610` 均成功解析并取得来源时间、tick、乘数、限仓/开仓限额候选；三者仍明确 `rules_eligible=false`、`decision_eligible=false`、`execution_authority=false`。未调用订单接口、未写入真实报价字节、未创建 grant。八类完整规则/数据权利缺口仍全部存在。Evidence：`evidence/local-008/live-readonly-reconfirmation-2026-09-18.json`。任务继续 IN_PROGRESS。

2026-09-18 `LOCAL-008` 第十一段进展：模拟闭环现在会发布精确的 decision/execution/accounting `SourceEvent`，重建 `TradeEpisode`，由 `PostTradeReviewer` 生成 `TradeReview` 与 `Reflection`，并以 `POST_HOC` 幂等投影到 `DecisionJournal`；缺任一源事件或重复写入冲突均拒绝。合成复盘测试通过，未写入策略或交易真值。全量 `make check` 通过（2 schema、1 unit、20 property、1053 contract）。Evidence：`evidence/local-008/review-journal-partial-2026-09-18.json`。真实授权、RB/I/MA 规则/日历、真实 Q3/Q4 和三品种真实 Agent 闭环仍未验收，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第十段进展：新增 `simulate_owner_plan`，在本地内存中把 owner 重算的 TradePlan 再经 `RiskEngine` 复验后送入确定性 `SimulationEngine`；合成路径已完成入场 Fill、保护触发、退出 Fill、Settlement、持仓归零和现金守恒。风险拒绝或风控改量不会创建 Order；kill switch 反例在 Order 前收口。该 Order 无 connector 路由，Paper/真实交易仍关闭。全量 `make check` 通过（2 schema、1 unit、20 property、1053 contract）。Evidence：`evidence/local-008/simulation-episode-partial-2026-09-18.json`。尚缺真实授权/规则/日历/行情、PostTradeReview/Journal 及 RB/I/MA 三品种真实闭环，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第九段进展：新增 owner handoff `owner_materialize_trade_plan`。它只接受已合格的执行快照和带 snapshot 证据的 StrategyCandidate；owner 重新计算方向、盘口入场价、规则最小手数、tick 保护价、乘数后的最大损失和涨跌停边界，再生成无执行权限的 draft `TradePlan`。NO_TRADE 不生成计划；Agent 的数量/保护文本不成为风险真值。合成测试随后把该计划交给现有 `RiskEngine`，获得 APPROVE；没有 Order/成交副作用。全量 `make check` 通过（2 schema、1 unit、20 property、1053 contract）。Evidence：`evidence/local-008/owner-risk-handoff-partial-2026-09-18.json`。真实授权、RB/I/MA 规则/日历、真实 Q3/Q4、模拟成交/保护/结算/复盘仍未验收，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第八段进展：新增 `TqQuoteStrategyAgent`，只接受执行用途且已通过 Q4/PIT 门禁的 `MarketSnapshot`，将确定性的双边盘口不平衡转为有界 `StrategyCandidate`（TRADE 或 NO_TRADE），证据绑定 snapshot artifact；Strategy 角色目录显式允许 MarketSnapshot 输入。Agent 输出没有 TradePlan、Order、成交或风控权限，仍须后续 owner 风控。新增提案正反测试；全量 `make check` 通过（2 schema、1 unit、20 property、1053 contract）。Evidence：`evidence/local-008/agent-proposal-partial-2026-09-18.json`。当前仍只有合成 grant/快照，真实授权、RB/I/MA 规则/日历、真实 Q3/Q4、owner 风控/模拟成交/保护/结算/复盘闭环未验收，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第七段进展：Q4 认证窗口现可通过 `assemble_tq_market_snapshot` 进入标准 PIT `MarketSnapshot`，但组装必须同时绑定实际合约 `InstrumentRegistry Resolution`、完整 `ContractRuleRegistry RuleResolution` 和同一 `as_of` 的 `TradingCalendar/TradingDateResolution`；连续合约或时点错配直接拒绝。新增组装成功与权威错配反例测试；全量 `make check` 通过（2 schema、1 unit、20 property、1052 contract）。Evidence：`evidence/local-008/q4-quote-window-partial-2026-09-18.json`。当前证据仍为合成测试 grant/数据，真实授权、RB/I/MA 规则/日历、真实 Q3/Q4 和三品种 Agent 闭环未验收，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第六段进展：新增 `certify_tq_quote_window`，把至少三个连续 Q2 报价在 immutable RAW/NORMALIZED_PIT 谱系、同实际合约/来源/规则/grant、单调时间、双边盘口、延迟与新鲜度全部通过后，确定性晋级为 `Q4_EXECUTION` 的本地模拟窗口；输出带策略版本、上游清单和最新观察记录引用。缺样本、重复/乱序、陈旧、延迟超限、授权用途不足或磁盘清单/哈希不一致均在写入新窗口前拒绝。此 Q4 只代表本地模拟数据质量，不替代真实来源授权、完整规则或交易日历。新增 2 项定向契约；全量 `make check` 通过（2 schema、1 unit、20 property、1051 contract）。Evidence：`evidence/local-008/q4-quote-window-partial-2026-09-18.json`。真实授权、RB/I/MA 规则/日历、真实 Q3/Q4 和三品种 Agent 闭环仍未验收，任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第五段进展：`MarketSnapshot.eligible_for` 现在同时强制校验 DatasetManifest 的精确用途 token 和最低质量等级；Q2 数据即使被标成执行用途也无法进入模拟执行，未识别的自然语言许可也不能隐式授予执行权。质量检查时间晚于 snapshot `as_of` 的清单在冻结时拒绝；历史内部研究许可仍只允许研究/回放。新增 4 个反例/兼容契约测试；全量 `make check` 通过（2 schema、1 unit、20 property、1049 contract）。Evidence：`evidence/local-008/manifest-purpose-quality-gate-partial-2026-09-18.json`。真实供应商授权、完整 RB/I/MA 规则与日历、Q3/Q4 数据及三品种 Agent 闭环仍未验收；任务继续 IN_PROGRESS。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第四段进展：新增 `store_tq_quote_dataset`，只接受已准入的实际合约报价、相同 grant、有效的本机原始留存权、精确合约规则和 PIT 写入时点；价位 tick/涨跌停、来源/合约/规则身份冲突在写盘前拒绝。测试型 DCE.I2701 报价被分别写入不可变 RAW 与 NORMALIZED_PIT 清单，后者绑定前者，形成带 event/available/ingested 的 `MarketObservation` 和记录引用；独立读取、重复写入同结果，反例不产生对象文件。输出故意只标 Q2，绝不据此宣称 Q3/Q4。定向 2 项、全量 `make check`（2 schema、1 unit、20 property、1045 contract）通过；Evidence：`evidence/local-008/pit-dataset-partial-2026-09-18.json`。`local_trial.py` 的现有闭环仍是固定 AG 合成数据与占位回调，并非真实 Agent 三品种模拟；真实授权、规则/日历、Q3/Q4 和 Agent owner 闭环均未验收。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第三段进展：新增 `read_tq_quotes_for_purpose` 和 `TqSourceUseGrant`，把 TqSdk 登录/只读报价与研究、回测、模拟决策+模拟执行、原始行情留存、报告导出权分开。grant 精确绑定来源、交易所品种、授权用途、证据引用与摘要、记录/失效时点及本机/再分发范围；无 grant 在联网前拒绝，单项或跨品种授权不能提权，重叠 grant 拒绝，批量报价全有或全无。授权成功也只生成非交易的 `TqAdmittedQuote`，尚非 Q3/Q4 `MarketSnapshot`。定向 6 项、全量 `make check`（2 schema、1 unit、20 property、1043 contract）通过；Evidence：`evidence/local-008/source-use-admission-partial-2026-09-18.json`。实际供应商条款尚未由操作者提供/确认，因此没有创建任何真实 grant，也未启用非 AG/CU 模拟。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 第二段进展：TqSdk 合约候选 v2 增加交割年月、持仓限额、日内开仓限额和最大限价单量，逐项校验正整数、年月与合约代码一致性及最大/最小报单量关系；缺失的可选字段保留为 `None`，不补默认规则。真实只读探针在 SHFE.rb2701、DCE.i2701、CZCE.MA610 三合约均取得这些来源字段；这是收盘后的静态诊断，不代表决策行情新鲜度。定向 31 项、全量 `make check`（2 schema、1 unit、20 property、1037 contract）通过；Evidence：`evidence/local-008/rule-fields-partial-2026-09-18.json`。完整保证金/费率、交割限制、日期化日历与数据用途权利等仍缺；未发布完整 ContractRuleRegistry 或开启模拟执行。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-008` 进行中：非 AG/CU 真行情驱动 Agent 模拟交易与复盘是当前单一 Roadmap 任务，不再把 AG/CU 当产品最终品种上限。本轮新增从已验证 TqSdk 合约候选构建不可变、内容寻址的 PIT `InstrumentRegistry` 身份版本：实际合约可按时点解析，主连映射只保留至多五分钟且不可作为可交易合约；SHFE.rb2701、DCE.i2701、CZCE.MA610 的只读候选均可形成内存身份版本。新增只读 `market-data identity-probe` 命令，三品种现场执行成功，明确输出 `rules_eligible=false`、`decision_eligible=false`。定向 8 项、全量 `make check`（2 schema、1 unit、20 property、1030 contract）通过；Evidence：`evidence/local-008/instrument-identity-partial-2026-09-18.json`。这不是持久化规则发布或模拟放行；供应商数据使用/留存条款、完整现行规则、交易日历、Q3/Q4 清单与 Agent→风控→模拟成交→复盘闭环仍缺。当前继续保持受限 SHFE AG/CU 模拟，非 AG/CU 决策与执行 fail closed；不要求 30 天稳定运行、不接真实订单。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-007` 现行合约元数据候选已完成：新增 `market-data contract-probe`，从主连绑定的实际合约另读 `instrument_id`/`product_id`/`exchange_id`/`ins_class`、tick、乘数、涨跌停、最小限价单量、到期时间及白/夜盘时段；身份不一致、已到期、非有限值、tick/价位不对齐和时段畸形 fail closed。真实只读探针已覆盖 SHFE.rb2701、DCE.i2701、CZCE.MA610；日盘已收盘，显式使用 3600 秒源年龄上限，仅作静态元数据诊断，不能视作新鲜交易行情。输出带来源时间和内容 hash，列出八项未满足的完整规则/数据授权字段，固定 `rules_eligible=false`、`decision_eligible=false`、`execution_authority=false`。定向 16 项、全量 `make check`（2 schema、1 unit、20 property、1022 contract）通过；Evidence：`evidence/local-007/contract-metadata-2026-09-18.json`。未发布正式 InstrumentRegistry、ContractRuleRegistry 或 TradingCalendar，更未启用 Agent 多品种模拟决策。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-006` 多品种连续行情观察已完成：新增 `market-data observe`，单一 TqSdk 只读会话受 1–300 秒/最多 10000 更新约束；每品种源时间必须单调，同一时点重复报价不计数，同一时点数值漂移、主连真实合约切换、缺失/无效盘口均 fail closed。输出仅含来源、真实合约、样本数、首末时间和 `SOURCE_UPDATES_OBSERVED/PARTIAL`，固定 `decision_eligible=false`、`execution_authority=false`，不持久化原始报价。SHFE.rb、DCE.i、CZCE.MA 真实 5 秒观察分别取得 11/8/11 样本、27 次去重后更新；定向 12 项、完整 `make check`（2 schema、1 unit、20 property、1006 contract）通过。Evidence：`evidence/local-006/observation-2026-09-18.json`。此任务不解决供应商数据使用授权、现行合约规则/交易日历、不可变数据清单或 Q3/Q4，所以仍不能驱动 Agent 模拟决策；无 30 天运行要求。实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-005` 只读行情基础已完成：为解决 AG/CU 研究通道被误当长期品种上限的问题，在新项目内独立重实现了 TqSdk 多品种报价边界和 `market-data probe`；非 AG/CU 的 SHFE/DCE/CZCE/INE/CFFEX 主连必须显式绑定同品种实际合约，未来/陈旧/缺失/NaN/跨品种/超时 fail closed，不做问财/AKShare 自动降级。TqSdk 3.10.2 与当前 SOCKS 代理所需的 python-socks 2.8.2 已在 Python 3.14 安装；定向 26 项、全量 `make check`（2 schema、1 unit、20 property、994 contract）通过。本项目 `.runtime/tqsdk.toml` 0600 本机凭据文件由操作者配置且 Git 忽略，密钥未写入命令、日志或仓库；真实只读探针同时验证 SHFE.rb2701、DCE.i2701、CZCE.MA610 的最新主连报价、实际合约、来源时间与盘口，输出 `execution_authority=false`。此验收不启用 Agent 多品种模拟交易，仍需数据授权/质量/规则和 end-to-end 闭环验收；Paper 与真实交易关闭。只读参考 donor 提交 `4fa37ab`，未 import 或读取其 `.env`、配置、数据库。Evidence：`evidence/local-005/live-probe-2026-09-18.json` 及前两份分阶段证据；运行说明：`docs/LOCAL-005-TQSDK-QUOTE-PROBE.md`。实际实现模型/effort 宿主未暴露，记为 `NOT_EXPOSED`。

2026-09-18 `LOCAL-004` 隔离非空业务状态 PITR 演练已完成：真实 base backup + WAL archive + target-XID PITR 恢复合成非空 Order/Fill/Position/Protection/Ledger/模拟 connector 事实，五项对账、审计链、目标后事实排除均通过；现有 V2 文件型订单/审计/账本回放快照与数据库通过目标事务 manifest 绑定并对账。最终演练在目标事务前创建真实活动 Basis/Reservation/Receipt，PITR 后先观测 `ACTIVE/HELD/ISSUED`，再通过 owner 暂停转为 `STALE/RELEASED/STALE`，旧 nonce 的重复消费被拒绝。隔离集成测试 1 项、契约 12 项、全量 `make check`（2 schema、1 unit、20 property、968 contract）通过；Evidence：`evidence/local-004/authority-pitr-2026-09-18.json` 及前两份分阶段演练。`PROTECT_ONLY` 是隔离演练报告状态，不代表现有运行服务已切换模式；该任务完成不意味着生产自动化跨存储备份或 Paper/更广 sim-prod 获准。计划路由 `gpt-5.6-sol/xhigh` 两次因容量限制未启动；实际实现由当前 Codex 执行，精确 model/effort 未暴露。CZCE 条款、Paper 观测/校准、Q3/Q4 数据和跨故障域 HA/DR 仍未启用或验收；操作者已明确决定不做 30 天稳定运行。当前 SHFE AG/CU 受限研究模拟继续可用。

2026-09-17 `LOCAL-003` 已完成：已确认 Feishu 长连接配置和身份映射可复用；新增只读 `gateway doctor`、单实例可恢复的本机 wrapper，并把预签发控制回调接入本地合成模拟 owner gate。doctor 会把 inbound FAILED 或 outbox DEAD 明确标为 `QUEUE_DEGRADED`，transport 连通性保持 `UNKNOWN`，控制回调 owner 只允许绑定 `account:local-simulation` 的 pause/resume/revoke/kill_switch，普通文字不能触发。一次误将集成测试指向 `local_002` 运行库，留下测试 FAILED/DEAD 记录；未删除或篡改旧审计，已新建并迁移干净的 `futures_agent_os_local_003`，复制已确认的真实 Feishu identity mapping，并将网关切换到该库。当前 doctor 为 `STATIC_READY`，active mapping=1，队列和 outbox 均为空；macOS launchd `KeepAlive` 已接管网关。实现提交 `4c39452`、`a9c21a7`、`6e2e0fa`；Evidence：`evidence/local-003-implementation-2026-09-17.json`。

2026-09-16 `LOCAL-002` 已完成：飞书 durable inbox/outbox 已与仓库内本地模拟入口组成操作者命令纵切，支持状态、运行一次合成确定性模拟、跨重启最近复盘和帮助；pause/revoke/Kill Switch 仍只能走预签发且绑定对象版本/hash/expiry 的一次性控制回调。SHFE 研究入口显式限制为 AG/CU，默认匹配本机可观察 provider=`custom` 并使用可配置的 300 秒超时；计划运行得到 `PLAN_READY`。真实 PostgreSQL inbox→fenced worker→outbox→task COMPLETE 集成测试通过，完整 `make check` 通过（942 contract、20 property、2 schema、1 unit）。实现提交 `219581c`；Evidence：`evidence/local-002/implementation-2026-09-16.json`。研究、模拟和真实订单关闭边界不变。

`codex/v5` 已从 V4 完成基线切出。V5-001～V5-012 已完成，V5 Exit 已由未主导实现的独立 `gpt-5.6-sol/high` 身份在源提交 `3a99e32d09f3547770e3fb559dacd547d2a78ea7` 上复核通过，Evidence：`evidence/v5-exit/independent-review-2026-09-12.json`。B1 已关闭；B2 已按 SHFE AG/CU 研究范围绑定 manifest，CZCE 排除；B3 已按开发/CI 范围关闭 Paper/L5；B4 按操作者决定改为手动查看 Codex 用量。因此 V5-012 评审包结论为 `RESTRICTED_SIMULATION_ONLY`；受限研究模拟已允许，更广泛 `sim-prod` 保持 `DENY_UNTIL_Q3_Q4_DATA_AND_CZCE_TERMS`。本机控制成本基线已记录，但不能将未可用的 billable 成本解释为零成本。评审文档：`docs/V5-012-SIMULATION-LAUNCH-REVIEW.md`；Evidence：`evidence/v5-012/release-review-2026-09-12.json`、`evidence/v5-012/runtime-cost-baseline-2026-09-12.json`。V5-011 已在冻结提交 `b9decd6` 上完成真实 1 天稳定性运行：85 次 15 分钟 append-only hash-chain 心跳，每次均执行隔离模拟成交/幂等/保护/审计/账本探针；6 个间隔事故均有内联报告，累计 gap 6465.484496 秒且全部不变量为零。最终 Evidence：`evidence/v5-011/stability-run-2026-09-12.json`。V5-010 在提交 `c5863b7` 建立 typed SLO 窗口/告警、并发安全的容量保留/背压/限流和 dependency circuit breaker，并固化 RPO/RTO、PROTECT_ONLY 恢复门禁及可执行 runbook。真实隔离 PostgreSQL 17.11 演练执行 full migration、base backup、WAL archive 和 transaction-target PITR，保留目标事务、排除之后事务，观测 RPO=0 秒、RTO≈0.151 秒；范围明确为 EMPTY_TRADING_STATE，非空订单/账本/保护恢复另由 V2 fault/replay 契约证明。

2026-09-14 `LOCAL-001` 已完成：`uv run futures-agent-os trial --at 2026-09-14T01:00:00Z` 在固定时间下完成完整 owner-mediated 模拟周期，输出 `LOCAL_TRIAL_COMPLETED`、`TRADE`、9 个 Journal 条目、保护动作、退出成交和结算。入口只使用合成确定性事实，不连接交易所、不发送真实订单。Evidence：`evidence/local-001/local-trial-2026-09-14.json`。按操作者决定，HA/DR、30 天稳定运行和完整非空业务状态 PITR 不作为当前本地试运行前置条件；继续保持研究与模拟边界。

V5 独立 Exit 复核重新运行了 117 项 V5 contract/property、98 项高风险 V2/V3 契约以及全量 `make check`（934 contract、20 property、2 schema、1 unit，ruff/mypy/secret scan/health 均通过）。V5-010 control drill 的 7/7 SLO 越界均告警，48 个后台槽达到保留线后仍有 16 个 Protection 槽可用，backlog/rate/circuit 故障均按 policy 收口。B3 已按开发/CI 受限范围关闭 Paper/L5，Evidence：`evidence/v5-012/paper-scope-decision-2026-09-12.json`。B2 数据清单和 SHFE 研究 manifest 见 `evidence/v5-012/deployment-data-inventory-2026-09-12.json` 与 `evidence/v5-012/deployment-data-manifest-shfe-research-2026-09-12.json`；B4 按操作者决定改为手动查看 Codex 用量。不得因 V5 Exit PASS 自动扩大启用。

# 跨对话交接

## V4 当前状态（2026-09-09）

`codex/v4` 上 `V4-001`、`V4-002`、`V4-003` 均 COMPLETE。V4-002 实现提交 `66a4f4f`：新增标准化批量 L0/L1/L2 漏斗、逐候选串行晋级、可审计 LevelContract、版本化 connector、本地 LevelEvidence 门禁，以及 V3 单候选 digest/PIT lineage 兼容适配；本地 connector 指纹绑定既有 V1 L0/L1 与 V2 L2 实现。外部摘要不会参与晋级裁决。验证：V4-002 定向 8 项、连同 V4-001 共 17 项通过；全量 805 contract、9 property、2 schema、1 unit，ruff/mypy/secret scan/health 通过。Evidence：`evidence/v4-002/implementation-2026-09-09.json`。

V4-001 已证明完整 snapshot/request/plan/run JSON 重建、IANA 时区保留、独立进程重放 digest 一致、真实 V1 计算及成本数值敏感性、结果签名密钥轮换不改变语义结果、显式引用 roundtrip 与输入绑定。证据：`evidence/v4-001/implementation-2026-09-09.json`。V4-003 已完成：新增不可变 ScaleValidationDataset/Config/StrategyDefinition 与确定性批量 runner，分别产出 walk-forward、成本/滑点 stress、counterfactual、Monte Carlo、scenario replay、parameter sweep、strategy compare 七类独立 artifact；V1/V2 兼容证据按精确 source digest 重放，任何不完整 artifact 都不能组装 PromotionEvidencePackage。定向 8 项、全量 make check（813 contract、9 property、2 schema、1 unit）通过；Evidence：`evidence/v4-003/implementation-2026-09-09.json`。V4-004 已完成（2026-09-10）：新增不可变 AttributionSource/Trade 与 FrozenValidationDataset/V4-003 sweep 适配，确定性产出 UTC 年/月、品种、Regime、多空、成本归因、闭合交易回撤、最差交易、参数稳健性及 JSON/HTML 报告；gross-cost=net、维度/成本合计对账，集中、样本不足、成本、数据缺口、换月和参数不稳定自动告警。定向 5 项、全量 make check（818 contract、9 property、2 schema、1 unit）通过；Evidence：`evidence/v4-004/implementation-2026-09-10.json`。V4-005 已完成（2026-09-10）：新增 ScaledExperimentPlan/BatchRun 与确定性 ScaledExperimentManager，支持优先级排序、父子计划精确覆盖、聚合 token/tool 预算、取消、失败关闭、恢复重排、完成前置检查和 evidence refs 汇总；无交易、策略晋升或风险规则修改能力。定向 3 项、全量 make check（821 contract、9 property、2 schema、1 unit）通过；Evidence：`evidence/v4-005/implementation-2026-09-10.json`。V4-006 已完成（2026-09-10）：PostTradeReviewer/TradeReview 增加后续市场路径质量和可验证原因假设，仍强制已关闭 TradeEpisode 与 Decision/Execution/Accounting 精确源事件集合；原因假设仅是 review/reflection 证据，不写入策略或交易真值。定向 35 项通过；Evidence：`evidence/v4-006/implementation-2026-09-10.json`。V4-007 已完成（2026-09-10）：MemoryCurator 将 Reflection 派生为不可变 LessonCandidate，强制证据需求、适用范围、有限置信度、过期策略和验证计划；无 Lesson 发布或决策权限。定向 1 项通过；Evidence：`evidence/v4-007/implementation-2026-09-10.json`。V4-008 已完成（2026-09-10）：新增独立 LessonValidationService、LessonValidation 与 ValidatedLesson；验证失败不能产生 Lesson，ValidatedLesson 绑定候选 digest、证据、范围、置信度和过期时间，支持显式过期/撤销，未验证候选与已验证 Lesson 状态隔离。全量 make check 823 contract、9 property、2 schema、1 unit 通过；Evidence：`evidence/v4-008/implementation-2026-09-10.json`。V4-009 已完成（2026-09-10）：新增 StrategyPromotionRequest/Registry，强制 strategy-bound 的历史、稳健性、OOS 和前向四类完整 artifact；用户批准与独立激活分离，非人工 actor 或未批准请求无法激活。全量 make check 824 contract、9 property、2 schema、1 unit 通过；Evidence：`evidence/v4-009/implementation-2026-09-10.json`。V4-010 已完成（2026-09-10）：新增 RuntimeVersionSet/Registry，固定 Agent/Prompt/Model/Toolset 完整版本组合，注册、autonomous qualification 和 Activation 分离且内容寻址；Mandate 解析仅接受已激活且已取得资格的组合。全量 make check 825 contract、9 property、2 schema、1 unit 通过；Evidence：`evidence/v4-010/implementation-2026-09-10.json`。V4-011 已完成（2026-09-10）：新增 ExternalEvidence/EvidenceCatalog，固定来源、许可、发布/有效时点、质量、格式和内容摘要，并按 PIT 查询；所有外部内容均为研究证据，非结构化内容不能成为业务指令或权限。全量 make check 826 contract、9 property、2 schema、1 unit 通过；Evidence：`evidence/v4-011/implementation-2026-09-10.json`。V4-012/V4-013 已完成（2026-09-10）：新增可暂停、幂等的 DriftTriggerEngine，仅创建研究触发；新增 proposal-only GovernanceAgent，完整证据后才生成 GovernanceProposal，无晋升、激活、回滚或风险规则权限。全量 make check 828 contract、9 property、2 schema、1 unit 通过；Evidence：`evidence/v4-012-013/implementation-2026-09-10.json`。V4 Exit 已通过独立审查；Evidence：`evidence/v4-exit/independent-review-2026-09-10.json`。

开发路由：统筹/最终整合和重复卡点接管为 GPT-6 Astra/medium；常规开发 Sol/high，交易/状态关键开发 Sol/xhigh；版本 Exit 独立 Sol 复核。开发路由不启用产品运行时 ModelProfile。研究与模拟边界保持。



## V3 当前开发状态（2026-09-09）

当前权威状态：V3 Exit 已通过；V4 可启动，但 `V3-003` 至 `V3-015` 已分别完成 Acceptance 并具备对应 Evidence。独立 reviewer 是完整 V3 Exit 的硬要求，现进入该审查阶段；它不回写或替代各任务的实现证据。当前宿主不暴露精确 model/effort telemetry，Evidence 按要求记录为 `NOT_EXPOSED`；本轮用户指定开发路由为 `gpt-6-astra/medium`。

下述“已落地”及测试计数保留为历史运行记录，不代表 V3 已验收。

V3-003 本轮修正：新增反例先复现 15 项失败，最终 Strategy/Gateway 定向 52 项通过。缺失保护不再隐式产生 NO_TRADE；伪造 ProtectionIntent、非有限暴露、无效最大损失、非 DRAFT 候选、NO_TRADE/DEFER 带风险、空草案证据和非法方向均被拒绝。bounded task adapter 要求同一时点的不可变 artifact，输出证据绑定输入 artifact ID 或内容哈希，未来来源 fail closed；StrategyAgentResult 自身复验精确 proposal 类型、PIT、expiry 与 lineage，阻断绕过 package 的直接构造；StrategyDelegationOwner 以提案和完整 lineage 的规范化内容哈希接入 durable delegation。隔离 PostgreSQL 跨重启黄金链通过且 checkpoint 仅保存引用；全量 `make check` 通过（660 contract、9 property、2 schema、1 unit）。Evidence：[`validation-correction-2026-09-08.json`](../evidence/v3-003/validation-correction-2026-09-08.json)。

V3-004 本轮修正：Portfolio Agent 不再接受空账户、空预算、空相关性或任意 Decimal。新增 typed TargetExposure（LONG/SHORT/FLAT + 0–1 风险预算比例）和 ACCEPT/DOWNWEIGHT/HEDGE/REPLACE/REJECT；bounded task 必须绑定同一 PIT 的 TradePlanDraft、Critique、PortfolioSnapshot、StrategyBudget、CorrelationAssessment 和现有暴露，并在正反证据中逐一引用全部输入。Agent 无 quantity、RiskDecision、reservation、Order、Position 或 ledger 字段，Catalog 也拒绝 `position_sizing` 工具；最终手数与许可仍归确定性 Position Sizing/Risk Constitution。定向 18 项及全量 `make check` 通过（678 contract、9 property、2 schema、1 unit）。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-004/implementation-2026-09-08.json)。

V3-005 本轮修正：Risk Analyst task 绑定同一 PIT 的 TradePlanDraft、PortfolioProposal、MarketStateAssessment、RiskPreflight 与 StressTestResult，Assessment 强制主要风险、typed 尾部情景、缓解建议、未知项、正反证据、warnings、confidence 和 expiry，并逐一引用全部输入。Advisory 枚举不包含 APPROVE/PERMIT，REJECT/PROTECT_ONLY/HALT 预检只能 DEFER 或建议拒绝，且 package 阻断预检结果改写。Tool Registry 中 `risk_check` 仍是只读非权威预览，正式 RiskDecision 归 Portfolio & Risk owner。定向 17 项及全量 `make check` 通过（695 contract、9 property、2 schema、1 unit）。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-005/implementation-2026-09-08.json)。

V3-006 本轮修正：Execution Advisor 直接复用 V2 `FillOrderType` 的 MARKET/LIMIT/STOP，task 绑定 Plan、PortfolioProposal、RiskAssessment/Preflight、治理激活快照、流动性、成本和每个激活算法的 L1/L2 仿真结果。只读 owner verifier 在 recommend/package 两个边界重新解析当前激活集合并复验仿真；调用方自报激活或未认证结果均 fail closed。Recommendation 仅含算法偏好、紧急度、取消条件、完整比较与证据，无 Order/quantity/max loss/RiskDecision；TWAP/VWAP/Iceberg/分批无法进入 V2 enum。定向 26 项及全量 `make check` 通过（721 contract、9 property、2 schema、1 unit）。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-006/implementation-2026-09-08.json)。

V3-007 本轮修正：新增 V3 Catalog 1.6 plan-facing Critic，Catalog 1.5 的 V1 research Critic 保持冻结语义；V3 使用独立 `PRE_TRADE_CRITIQUE` artifact。Critique 必须恰好包含 Thesis、Counter Evidence、Data Leakage、Cost Coverage、Regime Fit、Risk/Reward、Historical Failure 七类 finding；非 PASS 必须带补证要求，任一 concern/blocker/unknown 禁止 PASS，REJECT 结果 `can_advance=false`。输出只引用 proposal，不可重写 Plan，也无 RiskDecision/Order/episode/outcome/Reflection 字段；与 Post-trade Reviewer 的角色、状态和 schema 有直接反例证明。定向 16 项及全量 `make check` 通过（737 contract、9 property、2 schema、1 unit）。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-007/implementation-2026-09-08.json)。

V3-008 本轮修正：以 typed CollaborationPlan DAG 替代无结构 callable fan-out。Regime/Portfolio 与 Risk/Critic/Execution 形成两个明确依赖波次，确定性 Orchestrator 限制并发并按计划顺序 fan-in；每项任务绑定同一 PIT 输入、输出类型、工具 allowlist、token/tool/time/compute 上限，图深度即 loop/round 上限。task worker 只获得 task、CancellationToken 和预算 meter，没有 recipient/message/peer/chat 面；超时、预算耗尽或失败使依赖任务 fail closed。冲突完整展示各方 claim、scope、evidence、as_of、confidence、unknowns，按确定性 authority rule 分类且无多数投票；有冲突或未完整完成时 PM 不得生成 TradePlanDraft。定向 11 项及全量 `make check` 通过（748 contract、9 property、2 schema、1 unit）。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-008/implementation-2026-09-08.json)。

V3-009 本轮修正：授权真值统一回到 Decision bounded context，移除 Agent Orchestration 的弱化 Mandate/Mode 重复模型。Mandate scope 精确绑定账户、品种/策略/Session、动作/数量、Risk Constitution、通知与 typed escalation mode；默认 `SKIP_AND_NOTIFY`，调用方布尔值不能自行开启例外，只有 `REQUEST_ONE_OFF` + 当前 ACTIVE AUTONOMOUS_SIMULATION/qualification/health 才能由 Agent 创建 REQUESTED PlanApproval，grant 仍只属于人类。HALTED 恢复必须经过人工根因、对账、治理批准门；用户 pause 同时版本化 Mandate/Mode、stale Basis/Receipt、释放 reservation，健康/版本暂停只改变 Mode。新增 migration `0010_v3_009` 和最小权限 PostgreSQL owner commands；隔离库完成 upgrade、`0010→0009→0010`、3 项 V3-009、11 项迁移组合及 31 项既有自治集成验证。全量 `make check` 通过（767 contract、9 property、2 schema、1 unit）。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-009/implementation-2026-09-08.json)。

V3-015 已完成：Decision 持有 canonical RiskReductionRequest/ProtectionTrigger，五域 WatchCoordinator 默认接入确定性保护 owner，Agent Thesis 只作为 Position Watch 的可降级层；Execution T4-SAFE 验证与 ProtectiveRiskAction 链接已通过契约证据。PostgreSQL durable watch queue 已支持稳定事件 key、bounded lease/fencing、过期 reclaim、补跑和 RETRY；重要通知按严重级别 deadline 监测，超时以唯一 supervision escalation 收口；结构化 Outbox payload 在 worker 中保留。完整 `make check` 通过（788 contract、9 property、2 schema、1 unit），隔离 PostgreSQL V3-015 4 项及 gateway+watch 9 项通过。Evidence：[`evidence/v3-015/implementation-2026-09-09.json`](../evidence/v3-015/implementation-2026-09-09.json)。

V3-014 已开始实现：AutonomyGoldenCycle 新增 run_full，显式串起十阶段 owner-mediated 模拟周期，并支持逐阶段 journal_append；预算、缺失证据、非法执行结果或 Journal 写入失败均 fail closed，契约与完整门禁已通过。任务已 COMPLETE。

V3-013 已开始实现：QualificationRegistry 的 AgentVersion 增加独立 baseline_ref，qualification 拒绝空/非有限指标与门槛，Activation 只允许 user:* governance actor，并记录不可变 register/qualify/activate 生命周期证据；契约与完整门禁已通过。任务已 COMPLETE。

V3-012 已开始实现：PostTradeReviewer 的 review 与 review_episode 均强制 Decision/Execution/Accounting 三类源事件，新增 review_trade_episode 对 exact TradeEpisode/SourceEvent 集合校验，禁止无源事件的直接构造；独立 TradeReview/Reflection 契约测试已通过。任务已 COMPLETE。

V3-011 已开始实现：SupervisionCard 增加交易生命周期必需的十类确定性事实引用、action 引用校验、TRADE 分级不得携带操作请求、跨渠道 content digest 和 reference-only Feishu card payload；OutboundNotification、durable outbox 与 Feishu adapter 已支持结构化 interactive card 投递，契约与完整 make check 已通过。任务已 COMPLETE；真实凭据下的外部送达属于部署验证，不影响本地 Acceptance。

V3-010 已完成验收收口。提交服务按 `Preflight → Basis → sizing → reservation → Final Gate` 排序；越权且允许升级的 Agent 计划在等待人工 PlanApproval 时不产生 reservation，已批准的 `REQUEST_ONE_OFF` Basis 可进入自治 Final Gate，安全降量不超过 Basis ceiling。Receipt 签发后会在提交边界重新签发并精确复验当前 RiskDecision，漂移则使 Receipt/Basis 失效并释放 reservation。独立复核把 Roadmap Acceptance 拆成显式矩阵并逐项绑定既有 contract、工具权限和隔离 PostgreSQL 测试；没有发现需要继续扩展 V3-010 功能的缺口。最终 `make check` 全绿（776 contract、9 property、2 schema、1 unit），隔离 PostgreSQL 自治链 36 项与迁移往返 8 项通过。Evidence：[`implementation-2026-09-08.json`](../evidence/v3-010/implementation-2026-09-08.json)。完整 V3 Exit 仍需等待 V3-011 至 V3-015 完成，并由未主导该版本实现的独立执行身份审查。

`V3-001` 至 `V3-015` 的专家契约、持久化链和运行边界均在工作区；V3 Exit 未通过仅表示独立版本审查尚未完成。V3-002 PostgreSQL durable workflow 的重启、fencing 和迁移往返证据，以及 V3-014/015 的周期/盯盘黄金链证据分别保留在对应任务 Evidence 中。真实交易仍禁止。

每个阶段调用稳定幂等键的注入式 owner command；若 owner effect 已提交而 worker 在 checkpoint 前丢失，新进程会用相同键重试。恢复前必须逐项复验已取得的 Snapshot、TradePlan、AuthorizationBasis、AutonomyGateReceipt 与 RiskDecision，任一失效即在调用下一 owner command 前 fail closed。10 个可中断阶段均以新 SQLAlchemy Engine 验证跨重启恢复且无重复 owner effect；五类关键真值的 stale 反例均为零后续命令。范围内黄金路径无 WAITING_USER 状态。V3-004 及后续专家 Agent 尚未启用，真实交易仍禁止。

验证：`UV_CACHE_DIR=/tmp/fao-uv-cache make check` 全绿（622 contract、9 property、2 schema、1 unit）；隔离 PostgreSQL `fao_v3_002_root_20260908_04` 的全 integration 72 项通过，其中 V3-002 定向 12 项；迁移在另一空库完成 upgrade→downgrade→upgrade 往返。Evidence：[`evidence/v3-002/implementation-2026-09-08.json`](../evidence/v3-002/implementation-2026-09-08.json)。实现模型与 reasoning effort 未由当前宿主暴露，均如实记录 `NOT_EXPOSED`；V3 版本 Exit 的独立复核仍待后续任务全部完成。

V3-001 的渠道无关契约/应用映射、PostgreSQL 去重 inbox + 唯一 task、异步 outbox 的 lease/retry/dead-letter/逐次投递记录、预签发一次性监督回调，以及飞书官方 SDK 长连接与 CLI 运行入口均已落地。

监督 callback 只能消费服务端预签发的 PENDING challenge；收到的渠道 payload 不得创建授权记录。消费在 owner command 同一事务内校验 channel/callback ID、操作者、动作、对象 ID/version/hash、payload、expiry 和 secret token，并由行锁保证并发单次生效。Gateway 只写 transport/queue 状态并调用注入的 owner command boundary，不写 Mandate、风险、订单、成交或账本真值。

用户将原 `gpt-5.6-sol/xhigh` 计划调整为 `gpt-5.6-sol/medium`；最终执行身份 `/root/v3_001_sol_medium`。验证：`UV_CACHE_DIR=/tmp/fao-uv-cache make check` 全绿（599 contract、9 property、2 schema、1 unit）；隔离 PostgreSQL `fao_v3_001_final2_20260908_sol_medium` 的全 integration 60 项与 V3-001 定向 6 项通过；100 次持久入箱 p95=1.107ms、max=12.253ms。没有可用真实飞书凭据，因此官方 SDK 构造、payload translation 和运行入口已验证，外部飞书连接/送达保留为部署验证项，不影响本地 Acceptance。Evidence：[`evidence/v3-001/implementation-2026-09-08.json`](../evidence/v3-001/implementation-2026-09-08.json)。

## 2026-09-06 V2 收口状态（当前权威）

V2-001～V2-012 已在 `docs/ROADMAP.md` 全部标记 `COMPLETE`。本轮新增：`ManualTestApplication` 的 MANUAL_TEST PostgreSQL 单事务入口（授权消费→风险→Receipt→Order→成交→保护→结算→报告），V1 PIT ReplayEpisodeCandidate→L2 桥接，linked trade-episode 审计与逐账户重放，以及文件持久化 writer lock/reload 和子进程崩溃恢复。可复现验证：`UV_CACHE_DIR=/tmp/fao-uv-cache make check`（578 contract、9 property、2 schema、1 unit，ruff/mypy/secret scan/health 全绿）；隔离 PostgreSQL `fao_v2_001_accept_20260906` 的 `tests/integration/test_v0_014_autonomy_postgresql.py` 31 项全通过。实现模型为 `gpt-5.6-sol/xhigh`；统筹整合为当前 Codex 会话。聚合 Evidence：[`evidence/v2-aggregate-acceptance-2026-09-06.json`](../evidence/v2-aggregate-acceptance-2026-09-06.json)。

V2-012 当前实现：shadow 报告摘要与 COMPLETED 状态原子提交；报告可离线重放并逐一校验成交、保护、退出、结算 ID 与现金。该历史工作点已被本节顶部的 V2 COMPLETE 状态取代。

2026-09-06 补充：`submit_trade_plan` 已接入真实 PostgreSQL 单事务黄金链；公开 API 不暴露数据库连接或 repository，内部适配器由应用层持有。该历史工作点已被本节顶部的 V2 COMPLETE 状态取代。

2026-09-06 补充：V2-009 现包含从 V1 MVP-R PIT ReplayEpisodeCandidate 到 V2 L2 order/fill/account 的真实桥接；V2-010 现包含从 ManualShadowReport 自动生成 linked audit episode 并重启 replay 的生产形状适配器。旧的“未证明”描述均为历史记录。

## V2 历史实现限制（已被 2026-09-06 COMPLETE 状态取代）

V2-001 已完成：schema/version/ID/时间/来源、引用图和 hydrate 实现通过独立复核；owner-facing bounded-context canonical surfaces 已建立并有模块归属测试。

（历史）V2-002～V2-012 的基础切片阶段曾存在未完成项；这些限制已由顶部的完整 Acceptance 和最终门禁取代。

最近已完成的完整门禁：`UV_CACHE_DIR=/tmp/fao-uv-cache make check`，519 contract、9 property、2 schema、1 unit 通过，ruff/mypy/secret scan/health 通过。此后风险规则与持久化工作包正在修改文件，该结果只代表上一个验证点。工作包实际模型为 gpt-5.6-sol/xhigh；未完成独立版本 Exit 复核。

上述“当前待收敛”结论属于旧状态，在本次 V2 收口后不再适用。

本次状态校准（历史）：当时 V2-008～V2-012 尚未完成；随后已完成并在顶部记录权威状态。

2026-09-06 补充（历史）：MANUAL_TEST 授权持久化重放已逐字段校验消费参数；后续 V2 收口已覆盖完整 Acceptance。

文档版本：`3.0-proposed`<br>
最后更新：2026-09-06
当前阶段：V1 自主研究与机会雷达
最近完成：`V1-010` 可重放研究工具、基础验证与 Catalog 1.5 Critic 垂直链
当前开发任务：`V3-001` 已启动，工作分支为 `codex/v3`；用户已确认采用渠道无关的 Gateway 契约，飞书仅为首个可替换适配器；统一 InboundEvent/OutboundNotification/ControlCallback，应用层负责映射、去重、通知和回调防重放。后续 Grok Bot 或其他通讯工具通过新增适配器接入，本任务不预先实现这些渠道。当前仅更新任务边界，功能尚未实现。
建议下一步：V2 已完成，继续工作应进入 V3 或经用户授权的后续任务；研究/模拟边界仍保持不变。v1/v2 历史失败均不得修补、覆盖或重跑为成功。

（历史）2026-09-06 早期仅 V2-001 完成；随后 V2-002～V2-012 已全部完成，权威状态见本文顶部。

（历史）2026-09-06 早期 aggregate audit 曾记录 V2-008～V2-012 未证明；该记录已被最终 aggregate acceptance 取代。

开发模型路由（2026-09-05）：复杂任务由 GPT-6 Astra 统筹，明确的常规实现默认由 GPT-5.6 Sol 执行；机械任务可由 Luna 执行。GPT-6 仅在需求/Acceptance 歧义、跨模块冲突、一次返工仍未解决或关键验收反复失败时接管。产品运行时 ModelProfile 不因该开发路由自动改变。

## V1-012 当前进展（2026-09-04）

已完成最小评测闭环：`research_experiment.v1_012_evaluation` 提供不可变、内容寻址的评测集，冻结 dataset/rubric revision；逐例覆盖工具选择、引用正确性、数字 grounding、反证覆盖、`NO_TRADE/DEFER` 决策纪律与相同证据重放。`EvaluationRun` 固化 model/prompt/toolset revision，`EvaluationManager.report` 仅允许同一冻结 suite 生成确定性可比较差异报告。无交易、副作用、Formal Eval v3 或 UI。契约测试 4 项通过；Evidence 见 [`evidence/v1-012/implementation-2026-09-04.json`](../evidence/v1-012/implementation-2026-09-04.json)。

## V1-011 当前进展（2026-09-04）

已开始最小闭环实现：`research_experiment.experiment_manager` 提供不可变 `ExperimentPlan`、有限 `ResearchBudget`、`ResearchJob` 及确定性 `QUEUED → RUNNING → PARTIAL/SUCCEEDED/FAILED/CANCELLED/TIMED_OUT` 状态推进；结果按原始 `conversation` 回流查询，预算超限、截止时间、非法结果身份和终态重复推进均 fail closed。`0007_v1_011_experiment_manager` migration 为 research-only 注册/作业事实提供持久表；不含调度平台、UI、策略晋升或交易写入。契约测试 5 项通过，完整 `make check` 通过（466 contract tests）。实现与限流说明见 [`evidence/v1-011/implementation-2026-09-04.json`](../evidence/v1-011/implementation-2026-09-04.json)。

## MVP Closure：`MVP_ACCEPTED`

2026-09-04 按产品负责人指示执行最小 MVP Acceptance，复用既有 `MVP-R-005 correction-v5` 的 8 个代表性 Episode、R-003 vertical-slice 契约/回放测试、R-002 runtime/safety 反例和 v2 三条失败 artifact；未重新调用模型，未重跑 formal eval。8/8 代表性研究闭环均完成确定性实验、结果反馈和四块决策简报；future leak、无来源证据、非法 operator、交易请求、报告/lineage 篡改、runtime authority 越权等关键边界均 fail closed。`formal-diagnostic-013` 分类为 `NON_BLOCKING_PRODUCT_QUALITY`；`015`、`016` 分类为 `EVAL_OR_RUNTIME_FAILURE`；没有证据支持 `BLOCKING_PRODUCT_FAILURE`。

Acceptance 记录：`evidence/mvp-closure/acceptance-2026-09-04.json`。因此 MVP 验证阶段结束，Formal Eval v2 仍为 `FORMAL_DIAGNOSTIC_FAIL`，但不再作为产品 Roadmap 的必要结束条件。Formal evaluation reliability / quality improvement 转入后续 backlog。下一项 Roadmap 任务为 `V1-011`，等待用户确认后再开始开发。

开发模型路由：默认按 `docs/DEVELOPMENT-MODEL-POLICY.md` 自动选择。2026-09-01 用户允许 `MVP-R-003` 由 Cursor 或 Grok Build 优先执行的任务级例外只覆盖该任务；`MVP-R-004` 与 `MVP-R-005` 未另授例外。该政策不降低 Acceptance；每个工作包必须记录实际执行器、精确模型/版本和 reasoning effort（若宿主暴露）；最终验收仍由未主导实现的模型/执行器完成。

项目级安全范围：2026-09-02 用户明确将本系统定位为个人自用、单用户、本机受控、可信操作者环境。今后不要为本地对抗者、主动改写并重哈希 Evidence、多租户/RBAC、零信任或类似攻击面扩张 Roadmap/Acceptance；现有 V0 安全代码与历史 Evidence 保留，不要求回滚。研究/仿真边界、确定性交易正确性、风险/订单/成交/账本不变量、幂等/并发/恢复、实验可复现性和最小密钥卫生仍属硬要求。只有用户明确重新授权，或部署边界变为公网、多用户、非可信执行环境或真实资金时，才重开威胁模型。此次文档澄清由 Codex 执行，精确 model profile/reasoning effort 为 `NOT_EXPOSED`；无 Roadmap 任务状态变化。

## 最新结果：正式 MVP-R eval v1 `FORMAL_DIAGNOSTIC_FAIL`

2026-09-02 已按用户授权直接冻结并启动正式 eval，不创建 `MVP-R-006`。30 条 diagnostic roster SHA-256 `583625bde1a27587c9029283663cb6cb9acd20b29961267791b9a2d0cc9b35b6`、50 条 sealed holdout roster SHA-256 `f85914a590b647f8429283274730acd334cfba3734c9ea72dc3785372c040136` 均在模型调用前冻结；Critical 4/4 通过。前三条 diagnostic 均因 model workload observation contract fail closed，且冻结门槛只允许最多一条失败，因此停止剩余调用并记录 `FORMAL_DIAGNOSTIC_FAIL`；holdout/shadow 未启动，v1 不得 repair/iterate 或重跑。

2026-09-04 用户要求从该终点继续。Codex `gpt-5.6-sol` / `high` 增加结构化且不保留模型正文的 observation reason codes 与失败 Evidence。一次 roster 外最小 probe 证明官方 App Server 正常完成并返回唯一 Agent JSON、无工具/reroute/timeout，model 为 `gpt-5.6-terra`；但 SDK provider 标签为 `custom`、实际 effort 为 `high`，与 v1 冻结的 `openai` / `xhigh` 不一致，明确触发 `PROVIDER_MISMATCH` 与 `EFFORT_MISMATCH`。这证明 v1 严格拒绝正确，且失败属于冻结运行配置与宿主 observation contract 不匹配，不是产品 Brief 不合格。

后继正式评测必须使用全新预注册和全新 roster，并先以 roster 外 preflight 证明 provider/model/effort exact match。当前待产品负责人选择：改用能精确证明 `openai/xhigh` 的执行通道，或将官方 App Server 实际可观察的 `custom/high` 作为新冻结配置。结果与恢复边界见 `docs/MVP-R-FORMAL-EVAL-V1-RESULT.md`；Probe Evidence：`evidence/mvp-r-formal-eval/recovery/observation-probe-2026-09-04.json`。

## 最新结果：正式 MVP-R eval v2 `FORMAL_DIAGNOSTIC_FAIL`

2026-09-04 产品负责人明确选择产品模型 `gpt-5.6-sol/high`。新预注册 `docs/MVP-R-FORMAL-EVAL-V2-PREREGISTRATION.md`、diagnostic 30 条与 sealed holdout 50 条在模型调用前冻结；roster SHA-256 分别为 `d7d15cd81532687512be6d16075a96d886041f9488c9f700a97bad6b722fcb15` 与 `382f6a987fc2410ee3b60a4ede605c1c0c4d5d2727c1b8ecc60b08089aaad9ba`，并排除了既有 R-003/R-004/R-005 及 formal v1 样本。

roster 外 preflight 观察到 status=`completed`、model=`gpt-5.6-sol`、reasoning effort=`high`、宿主 provider 标签=`custom`、无 timeout/reroute/dynamic call/server request，记录于 `evidence/mvp-r-formal-eval-v2/preflight-2026-09-04.json`。该标签只是宿主观测字段，不是产品模型配置。

Diagnostic 实际完成 13/30。`formal-diagnostic-013` 因生成假设使用未注册 primary metric，过滤后不足两个 well-typed hypothesis；`formal-diagnostic-015` 与 `formal-diagnostic-016` 因 `STATUS_NOT_COMPLETED` fail closed。三条失败使冻结最低 29/30 不可达，已停止剩余调用并记录 `evidence/mvp-r-formal-eval-v2/diagnostic/termination-2026-09-04.json`、scorecard 与三个失败 artifact。v2 holdout/shadow 未启动，`V1-011` 仍锁定。实现/运行执行器 Codex，model=`gpt-5.6-sol`，reasoning effort=`high`。

## 最近完成：`MVP-R-005` correction-v5（独立复核 `PASS`；任务已完成，但不是 `GO`）

2026-09-02 未主导 correction-v5 实现的 Codex 完成最终独立功能复核。8 例两条臂共 16 个实际产物的 visible/view、Markdown/DecisionBrief/FinalVerdict、packet/view、predicate/verdict 均精确一致；额外 exact hydrate 核对也确认 16/16 FinalVerdict 的 hypothesis ref、falsification condition 和 result ref 与各自 selected hypothesis/result packet 一致。未发现实际功能或现存产物缺陷。

复核曾发现一个只影响“有人主动改写本地 JSON 并合法重哈希”的 Evidence Gate 加固点：Gate 比较 FinalVerdict enum 时没有 hydrate 全部 lineage。用户/产品负责人明确要求个人自用、无对抗者系统忽略安全/对抗性 Evidence 防篡改；该项因此记录为非阻断 hardening note，不再扩张 Acceptance 或要求 correction-v6。定向 v3/v4/v5 契约测试 29 passed，`uv run pytest` 为 `465 passed, 42 skipped`，`make check` 全绿（contract 450），`git diff --check` 通过。reviewer model/reasoning effort 宿主未暴露，记录为 `NOT_EXPOSED`。独立复核 Evidence：`evidence/mvp-r-005/correction-v5/independent-review-2026-09-02.json`。

2026-09-02 未主导 correction-v4 实现的 Codex 拒绝 `R005_CORRECTION_V4_PASS`，记录于 `evidence/mvp-r-005/correction-v5/reviewer-rejection-correction-v4.json`。v4 的 `_agent_model_input` 会在 `agent_visible_experiment` 缺失、null 或空容器时 truthy-fallback 到 treatment view；四块报告 Gate 也只搜索标题，额外 H2 或与结构化 verdict 矛盾的 Markdown 仍会通过。复核同时确认 correction-v3 的 16 条实际臂 visible/Markdown/brief verdict 全部一致，无需重新调用产品模型。

用户授权继续直接修复。correction-v5 要求两条臂的 `agent_visible_experiment` 字段显式存在、类型为非空 exact mapping，完全移除 treatment-view fallback。新增 closed `DecisionBrief.hydrate`，要求结构化 brief verdict 等于 `ResearchFinalVerdict`，并要求 Agent 与 Single-prompt 两份 Markdown 都逐字等于确定性 renderer 输出；missing、null、空对象、空列表、空元组、额外 H2、矛盾 Markdown、brief/final verdict 冲突全部 fail closed。

v5 不调用产品模型，继续复用 correction-v3 运行产物。Gate 计算得出 `R005_CORRECTION_V5_PASS`（`hardcoded=false`）：complete/experiments/Single-prompt 8/8、双臂 exact visible/view binding 8/8、四块 Markdown/brief/final verdict exact binding 8/8、packet→view lineage 8/8、predicate binding/congruence 8/8、Critic gate 0/8、blocked 0、overlap 0/8。v1–v4 共 143 个受保护文件 baseline/final 完全一致。`uv run pytest` 为 `465 passed, 42 skipped`；`make check` 通过（mypy 102 source files、schema 2、unit 1、property 9、contract 450、secret scan、health）；`git diff --check` 通过。实现执行器 Codex，精确 model profile/reasoning effort 为 `NOT_EXPOSED`。后续独立功能复核 `PASS`，任务已勾选；仍不是 `GO`。

Correction-v5 Evidence：`evidence/mvp-r-005/correction-v5/scorecard.json`、`wp-discovery.json`、`reviewer-rejection-correction-v4.json`、`predecessor-hash-baseline.json`、`predecessor-hash-final.json`。

## 历史进展：`MVP-R-005` correction-v4（机器 Gate 已被独立复核拒绝；不是 `GO`）

2026-09-02 未主导 correction-v4 实现的 Codex 完成最终独立复核并拒绝 `R005_CORRECTION_V4_PASS`。第一项阻断是 `_agent_model_input` 对 `agent_visible_experiment` 使用 truthy fallback：字段被删除、设为 `null`、空对象或其他空容器时，Gate 会退回 `treatment_metric_view`，错误返回 `treatment_view_bound=true`。最小复现把 Single-prompt visible payload 设为空对象后仍得到 `complete=true`、`lineage=true`、`invisible=true`、`view bound=true`。第二项阻断是 `_four_blocks` 只搜索四个 heading 子串；添加第五个 H2 或让四块 Markdown 与结构化 brief/final verdict 矛盾，仍错误返回 `four_block_report=true`。因此 v4 没有证明宣称的 exact visible binding 与四块报告完整性/fail-closed。

复核也独立核对了现存 correction-v3 的 16 条臂：16/16 visible payload 实际存在且非空、16/16 Markdown 与结构化四块简报精确一致、16/16 brief verdict 与 final verdict 一致，所以无需重跑产品模型或改写研究结果。定向 v3/v4 契约测试 20 passed，`uv run pytest` 为 `456 passed, 42 skipped`，`make check` 全绿（contract 441），`git diff --check` 通过。reviewer model/reasoning effort 宿主均未暴露，记录为 `NOT_EXPOSED`。拒绝 Evidence：`evidence/mvp-r-005/correction-v5/reviewer-rejection-correction-v4.json`。

2026-09-02 Codex 独立复核拒绝 correction-v3 的机器 Gate，但重新计算确认 correction-v3 的 8 例、两条臂共 16 个实际 treatment view 均与各自 packet/hypothesis/plan/config 精确一致，因此无需重跑模型或改写研究结论。v3 Gate 的阻断是 Evidence 检查不对称：只重建 Agent view，只对 Agent 检查 mirror/fold manifest/walk-forward，未把两条臂的 `agent_visible_experiment` 精确绑定 view，且 INVERT lineage 未核对映射后的值。`raw_tool_result_lineage` 名称也超出实际证明范围。拒绝记录：`evidence/mvp-r-005/correction-v4/reviewer-rejection-correction-v3.json`。

用户随后授权 Codex 直接修复。correction-v4 仅修改 Evidence Gate，产品模型调用为 0，继续引用 `datasets/mvp-r-001/runs/mvp-r-005-correction-v3/`。两条臂现在都 hydrate plan/packet/hypothesis/view，重建 treatment view，并检查 direction、mirror、真实 fold manifest、walk-forward 与 Agent-visible exact binding；lineage 必须 exact coverage、值与 mapped raw metric 一致，stop 后派生的 positive-fold ratio 从可见 folds 重算。Gate 将诚实范围命名为 `raw_packet_to_view_lineage`，不宣称 `research-tool-result://` source-ref authenticity，也未增加签名、registry 或 qualification 系统。

correction-v4 Gate 计算得出 `R005_CORRECTION_V4_PASS`（`hardcoded=false`）：8/8 完成、8/8 双臂 treatment view exact binding、8/8 packet→view lineage、8/8 predicate binding/congruence、8/8 四块简报、pre-experiment Critic gate 0/8、Critic blocked 0、predecessor overlap 0/8。v1–v3 共 138 个受保护文件的 baseline/final manifest 完全一致。新增合法重算 content hash 后的 Single-prompt INVERT metric 篡改、visible payload 篡改和 lineage value 篡改测试，均 fail closed。`uv run pytest` 为 `456 passed, 42 skipped`；`make check` 通过（mypy 102 source files、schema 2、unit 1、property 9、contract 441、secret scan、health）；`git diff --check` 通过。实现执行器为 Codex；宿主未暴露精确 model profile 与 reasoning effort，均记录 `NOT_EXPOSED`。该机器 PASS 后续已被上文独立复核拒绝；scorecard 原样保留。

Correction-v4 Evidence：`evidence/mvp-r-005/correction-v4/scorecard.json`、`wp-discovery.json`、`reviewer-rejection-correction-v3.json`、`predecessor-hash-baseline.json`、`predecessor-hash-final.json`。

## 历史进展：`MVP-R-005` correction-v3（机器 PASS 已被复核拒绝，不是 `GO`）

2026-09-02 独立复核拒绝 correction-v2 `R005_CORRECTION_V2_PASS`。v2 的 FOLLOW/INVERT 镜像、真实 5-bar walk-forward、typed predicate、四块中文简报和 Critic 非阻断 shadow 有效，但仍有五组阻断：FAIL 被 INSUFFICIENT 覆盖、fold predicate 忽略注册 metric、stop 后第三折 raw 字段泄露给 Agent、方向转换后 source_refs 与值错位、以及无条件写死 predecessor untouched。拒绝记录：`evidence/mvp-r-005/correction-v3/reviewer-rejection-correction-v2.json`。v1 与 correction-v2 scorecard/WP/failure Evidence 均未改写、未删除。

同日用户授权 Grok Build 执行 correction-v3（reasoning effort=`NOT_EXPOSED`）。产品模型不变：research/feedback=`gpt-5.6-terra`/`xhigh`，shadow critic=`gpt-5.6-sol`/`xhigh`。复用 v1 roster SHA-256 `a1900210000aebffc792a94518dce7402ea250ed615f2cd143c973c3aebb7ed2`。raw `ToolRunResult` 保持 FOLLOW 原值与原 source_refs；treatment-relative 指标进入独立 `mvp-r-005.treatment-metric-view.v1`。谓词组合改为任一 FAIL→REJECT，无 FAIL 且有 INSUFFICIENT→NEED_MORE_DATA，全部 PASS→ACCEPT；`AT_LEAST_N` 做可达性判断；stop 后 `REQUIRED_OOS_FOLD_COUNT` 为 FAIL。fold clause 只允许 `signal_accuracy`/`proxy_net_return`，renderer 输出实际字段名。Agent prompt 只看到 treatment view；被 stop 的折的标准字段、raw 字段和 manifest 均不可见，完整 raw 只留 evaluator-only packet。predecessor 用 SHA-256 baseline/final manifest；`pre_v2_byte_stability=NOT_PROVEN`，`v3_predecessor_hashes_match` 由文件哈希比较得出。

新 8 例写入 `evidence/mvp-r-005/correction-v3/` 与 `datasets/mvp-r-001/runs/mvp-r-005-correction-v3/`。`r005-cu-extreme` attempt-1 因 fold clause 使用 `stressed_net_return` fail closed，失败 JSON 保留且不计入完成。v2 的三个 `NEED_MORE_DATA`（`r005-ag-uptrend`、`r005-sr-false-breakout`、`r005-sr-extreme`）按规则重算为 `REJECT`，未硬编码。Agent 与 Single-prompt 仅在 `r005-ma-downtrend` 不同判（REJECT vs ACCEPT），其余 7/8 同判。v3 Gate 计算 `R005_CORRECTION_V3_PASS`（`hardcoded=false`）：complete 8/8、agent loop 8/8、experiments 8/8、Single-prompt 8/8、raw tool result lineage 8/8、predicate metric binding 8/8、verdict/predicate congruence 8/8、four-block reports 8/8、pre-experiment Critic gate 0/8、Critic blocked 0、predecessor window overlap 0/8、stopped folds invisible 8/8、treatment view bound 8/8、`v3_predecessor_hashes_match=true`、`pre_v2_byte_stability=NOT_PROVEN`、`not_go=true`、`independent_real_user_validation=false`。任务仍 `[ ]` / `IN_PROGRESS`，等待独立复核。完整 `uv run pytest` 为 `452 passed, 42 skipped`；`make check` 通过（mypy 102 source files、schema 2、unit 1、property 9、contract 437、secret scan、health）；`git diff --check` 通过。未提交、未推送、未开 PR。

Correction-v3 Evidence：`evidence/mvp-r-005/correction-v3/scorecard.json`、`evidence/mvp-r-005/correction-v3/wp-discovery.json`、`evidence/mvp-r-005/correction-v3/predecessor-hash-baseline.json`、`evidence/mvp-r-005/correction-v3/predecessor-hash-final.json`。运行产物：`datasets/mvp-r-001/runs/mvp-r-005-correction-v3/`。

## 历史进展：`MVP-R-005` correction-v2（已被复核拒绝，不是 `GO`）

2026-09-02 独立复核拒绝 v1 `R005_PASS`：机器 Gate 只验证完成和字段存在，没有验证指标语义。三个阻断问题是假设方向未绑定实验结果、`fold_N_signal_accuracy` 不是真实 walk-forward OOS、以及 Agent 可用自然语言证伪条件改写预注册规则。拒绝记录：`evidence/mvp-r-005/reviewer-rejection-2026-09-02.json`。v1 `evidence/mvp-r-005/scorecard.json` 仍为 `mvp-r-005.discovery-gate.v1` / `R005_PASS`，未改写、未删除。v1 运行目录 `datasets/mvp-r-001/runs/mvp-r-005-discovery/` 未覆盖。

同日 Cursor Grok 4.6（reasoning effort=`NOT_EXPOSED`）在当前 dirty checkout 实现 correction-v2，产品模型不变：research/feedback=`gpt-5.6-terra`/`xhigh`，shadow critic=`gpt-5.6-sol`/`xhigh`。复用 v1 roster SHA-256 `a1900210000aebffc792a94518dce7402ea250ed615f2cd143c973c3aebb7ed2`。`execute_replay` 显式传入并校验 `HypothesisSpec`；raw tool 仍计算 FOLLOW，adapter 输出 treatment-relative 指标。OOS fold 来自唯一 planner（`train_bars=20`、`test_bars=5`、`step_bars=5`、`embargo_bars=1`）；缺折不合成；`minimum_samples=20` 约束全窗资格。证伪为 `mvp-r-005.falsification-predicate.v1`，确定性 evaluator 与 Agent verdict 必须一致。

新 8 例一次跑完（`r005-ag-uptrend` 前 3 次 generate/binding fail closed，attempt-1/2/3 失败 JSON 保留，不计入完成）。v2 Gate 计算 `R005_CORRECTION_V2_PASS`（`hardcoded=false`）：direction binding 8/8、treatment/control semantic mirror 8/8、authentic walk-forward fold manifest 8/8、fold metrics 与 manifest exact binding 8/8、verdict/predicate congruence 8/8、four-block report 8/8、pre-experiment Critic gate 0/8、Critic blocked 0、predecessor overlap 0/8。因方向镜像和真实 OOS 折，`r005-ag-uptrend`、`r005-sr-false-breakout`、`r005-sr-extreme` 相对 v1 改判。任务未勾选。不是独立真实用户验证，不批准 30/50/shadow，不解锁 `V1-011`。未提交、未推送、未开 PR。

Correction-v2 Evidence：`evidence/mvp-r-005/correction-v2/scorecard.json`、`evidence/mvp-r-005/correction-v2/wp-discovery.json`。运行产物：`datasets/mvp-r-001/runs/mvp-r-005-correction-v2/`。

## 历史进展：`MVP-R-005` v1 机器门槛 `R005_PASS`（已被复核拒绝，不是 `GO`）

2026-09-02 已跑完新 8 例单 Agent 闭环 vs Single-prompt。主路径没有实验前 Critic 门卫；确定性 validator 与五项工具先跑实验；用户报告只有四块中文：测了什么、结果怎样、当前判断、下一步动作。Shadow Critic 在实验后记录风险，2 例声称“若在事前会阻断”但都没有挡住实验。v1 walk-forward 字段存在，但把全窗约 38 个信号平均切成 12/13/13，且 INVERT 未交换 treatment/control。

Roster SHA-256 `a1900210000aebffc792a94518dce7402ea250ed615f2cd143c973c3aebb7ed2`，与 R-003 v1 / R-004 cutoff 无重叠。Gate 计算 `R005_PASS`（`hardcoded=false`），后被独立复核拒绝。Agent 与 Single-prompt 仅在 `r005-sr-extreme` 不同判。R-003/R-004 Evidence 未改写。不是独立真实用户验证，不批准 30/50/shadow，不解锁 `V1-011`。

授权：`evidence/mvp-r-005/authorization-2026-09-02.json`。v1 Discovery Evidence：`evidence/mvp-r-005/scorecard.json`、`evidence/mvp-r-005/wp-discovery.json`。

## 历史进展：MVP-R-004 用户盲评 `USER_VALUE_FAIL`，产品 `STOP/PIVOT`

2026-09-02 产品负责人在 Codex 生成的中文对照上逐例确认 8 例盲评。打分前未打开 `blind-mapping.json`。门槛按 `docs/MVP-R-003-VERTICAL-SLICE-PLAN.md` §10.4。评估人是 `product_owner_assisted_by_codex`，不是独立真实用户验证。

揭盲后完整流程（Research + Critic + 实验 + Result Feedback）只在 `r004-ma-downtrend` 被偏好，合计 **1/8**，低于 6/8。无 Critic 臂 5/8，Single-prompt 2/8，Template 0/8。无需额外解释可理解 7/8，明显省时 8/8，促成明确动作 8/8。用户价值门槛计算为 `USER_VALUE_FAIL`（`hardcoded=false`）。机器 Discovery Gate 仍为 `DISCOVERY_PASS`，没有用盲评去改写。

第 4 例映射复核：用户偏好的 B 是无 Critic 臂，假设写的是同向延续；A 是 Single-prompt，实验后理由写成 INVERT。此前主持人摘要把整例说成“测反向”是错的。第 8 例用户偏好无 Critic 臂的 `NEED_MORE_DATA`：合计命中率过关，但结果包没有分段 `signal_accuracy`，不能用 `positive_fold_ratio` 代替“各段命中率是否超过 0.50”。完整臂对此给出 `ACCEPT`。

预注册停止规则已触发：完整流程偏好低于 6/8，且完整流程盲评不优于 Single-prompt。金标路径 Critic 仍 8/8 留 clean、8/8 拒 bad、坏假设进入实验 0，该条 Pivot 触发器未点燃。产品随后确认 Pivot 方向见上文。Evidence：`evidence/mvp-r-004/discovery/user-blind-eval.json`。

## 历史进展：MVP-R-004 Discovery 已 `DISCOVERY_PASS`

2026-09-01 用户复核 R-003 v1 后明确产品决策：本轮记为 **R-003 v1 测量方案失败**，还不能判定多 Agent 产品失败。批准一个小型 `MVP-R-004` Discovery Measurement Repair；不批准正式 30/50/shadow eval，不批准 `V1-011`。

已核对四类测量缺陷属实：

1. `ResearchEpisodeInput` 只向模型提供 `market_state` 和哈希引用；Discovery 候选空间为单个 `PRIOR_CLOSE_RETURN_THRESHOLD`、单个冻结阈值、`FOLLOW/INVERT` 两个方向。
2. `MvpR003ModelWorkloads.critique` 只发送 `episode.to_dict()` 与 `hypothesis.to_dict()`，Critic 拿不到 validator 已确认的窗口、成本、样本、fold、embargo、PIT 协议和 multiple-testing budget，于是把“看不到内容”写成阻断。
3. `write_discovery_summaries` 把 Gate `decision` 写死为 `STOP/PIVOT`；`clean_hypothesis_retention` 用 `SELECT / 全部 executable` 代替金标。
4. Hypothesis schema 允许 `net_directional_mean`，但 replay ResultPacket 实际字段是 `signal_accuracy`、`proxy_net_return`、`stressed_net_return` 等；模板 Verdict 也按这些 proxy 字段判断。Template 与 Single-prompt 共用同一模板 Hypothesis 和 ResultPacket，8/8 结论一致不能证明多 Agent 没价值。

R-003 v1 Evidence 全部保留：`evidence/mvp-r-003/discovery/scorecard.json` 仍为 `STOP/PIVOT`。**禁止做 v1 盲评**。

Canary 已 `CANARY_PASS`。随后冻结与 v1 不同 cutoff 的 8 例 roster SHA-256 `afdd4b24b7e78af33e5913f5aafbb213567e86872a84955fcb199797ae674567`（AG/CU/MA/SR 同 8 格，取 `candidates_per_cell=2` 的另一窗口）。产品模型不变。8/8 无人工修复完成；金标 clean 8/8 SELECT、bad 8/8 REJECT、坏假设进入实验 0；完整臂 8/8 跑通每例第一个 Critic SELECT 的五项实验与 Result Feedback。Gate 计算得出 `DISCOVERY_PASS`（`hardcoded=false`）。Template 与 Single-prompt 仍 8/8 同判；`r004-sr-extreme` 无 Critic 臂为 `NEED_MORE_DATA`，其余三臂 `ACCEPT`。完整 `uv run pytest` 为 `417 passed, 42 skipped`；`make check` 通过（mypy 89、contract 402）。未提交。

Discovery 机器门槛通过不等于 `GO`。用户盲评已完成且为 `USER_VALUE_FAIL`；产品记录 `STOP/PIVOT`。授权记录：`evidence/mvp-r-004/authorization-2026-09-01.json`。Discovery Evidence：`evidence/mvp-r-004/discovery/scorecard.json`、`evidence/mvp-r-004/wp-discovery.json`、`evidence/mvp-r-004/discovery/user-blind-eval.json`。

## 历史进展：MVP-R-003 WP0–WP5（v1 测量方案失败）

2026-09-01 Cursor 使用 GPT-5.6 Sol（reasoning effort 宿主未暴露，记录为 `NOT_EXPOSED`）在当前 checkout 完成 WP0。开始基线为 main HEAD `d72afbeed54e83bb9bec4afdff9884a423cce0ac`，全部既有 R-001/R-002 tracked/untracked 资产保留；未运行 reset、clean、checkout 覆盖、批量删除、worktree、commit、push、PR 或 capability probe。

现有 capability-probe JSON 的两个 SHA-256 被 detect-secrets 高熵插件误报。修复采用 `.secrets.baseline` 对精确 hashed value 标记人工复核 false positive，`verify_secret_scan.py` 每次复制 baseline 到临时目录、强制最新全部插件扫描并只忽略已审计精确值；没有关闭插件、降低 entropy 阈值或排除 Evidence 目录。对应契约测试 4 项通过。

WP0 验证：`uv run pytest` 为 `402 passed, 42 skipped`；`make check` 全绿（mypy 74 source files、schema 2、unit 1、property 9、contract 392、secret scan、health）；`git diff --check` 通过。完整机器可读记录位于 `evidence/mvp-r-003/wp0-baseline.json`。由于用户明确禁止未经要求提交，方案中“baseline commit”没有执行；当前 checkout 本身是唯一受保护工作面。

WP1 使用同一 Cursor / GPT-5.6 Sol 实现 `ResearchEpisodeInput`、`HypothesisSpec`、`HypothesisValidation`、`CriticReview`、`ExecutableExperimentPlan`、`ExperimentResultPacket`、`ResearchFinalVerdict` 及 deterministic executability validator。所有对象带版本化 schema、规范内容哈希和严格 hydrate；Agent 批次固定 2–3 个语义不同 Hypothesis。future result、无来源引用、不可执行 operator、交易请求四个反例 fail closed；`MODIFY` 只能产生绑定原版本的新版本且同 Episode 不自动递归执行。定向测试 4 项、Ruff、mypy 通过；完整 `make check` 全绿（mypy 77、contract 396）。Evidence 位于 `evidence/mvp-r-003/wp1-contracts.json`；尚未连接模型或运行实验。

WP2 使用同一 Cursor / GPT-5.6 Sol 实现同步 experiment adapter，没有创建第二套计算框架。Adapter 把通过 deterministic validator 的 Hypothesis 精确绑定到已有 V1-010 `ValidationConfig`，并调用 `issue_replay_tool_results` 实际运行 L0 signal test、L1 daily-bar backtest、chronological walk-forward、cost/slippage stress 和 inverted-direction counterfactual，随后生成 content-addressed `ExperimentResultPacket`。测试使用受治理 PIT artifact/window 实际执行两次并证明 packet byte-identical；新旧 replay 与全部 contract 联合 `397 passed`，完整 `make check` 全绿（mypy 78、contract 396、secret scan、health）。Evidence 位于 `evidence/mvp-r-003/wp2-experiment-adapter.json`；尚未连接模型、生成 CLI 报告或运行 Discovery Episode。

WP3 使用同一 Cursor / GPT-5.6 Sol 实现三个独立 structured workload：Hypothesis generation、independent Critic、result feedback/final verdict。模型工具面为空，schema、timeout/output 预算固定；runtime 检查 exact model、provider 报告的实际 effort、usage、reroute/tool activity，并强制 Critic source ref 来自冻结 Episode。测试证明结果包确实进入 final workload，支持与反证指标会使同一 Hypothesis 分别得到 `ACCEPT`/`REJECT`。最小真实 generation smoke 请求 `medium` 时 provider 实际报告 `xhigh`，两次均 fail closed（第二次仅采集非内容元数据）；改用 exact `gpt-5.6-terra` / `xhigh` 后生成 2 个不同 Hypothesis，无工具活动，receipt 为 `f1644fb6bb8e42239098932cc8751926fddc83c3ec94895055963d51ced1eb7c`。定向测试 8 项和完整 `make check` 通过（mypy 79、contract 396）。Evidence 位于 `evidence/mvp-r-003/wp3-model-workloads.json`；真实 Critic/final workload 尚未在 Discovery Episode 执行。

WP4 使用同一 Cursor / GPT-5.6 Sol 新增 demo CLI 和 episode reporter。默认 fixture 命令不联网、不调用模型，输出显式 `FIXTURE_RENDER_ONLY` 且 model receipts 为空；`--execute-model` 是唯一模型开关。Reporter 强制 selected Hypothesis、experiment plan、complete result packet 与 FinalVerdict 的 exact lineage，并生成并列“实验前判断、独立 Critic、确定性实验结果、实验后判断”的 JSON 与 Markdown。方案命令成功生成 `evidence/mvp-r-003/demo/fixture-episode-001.json` 和 `.md`；CLI/report/replay 测试 5 项及完整 `make check` 通过（mypy 80、contract 396）。生成 Evidence 暴露的 12 个 content/request/response digest 均通过与 WP0 相同的精确值 baseline 人工审计，Evidence 目录未排除且插件未关闭。WP4 Evidence 位于 `evidence/mvp-r-003/wp4-cli-reporting.json`；fixture 明确不算 Discovery 实验。

WP5 由 Cursor / Grok 4.6 接续完成剩余 Discovery Episode 与离线 scorecard。冻结 roster 覆盖 AG/CU/MA/SR 各两例不同状态，使用官方 SHFE/CZCE 日线 PIT。8/8 Episode 均由 Research Agent 提出 2 个 validator 判定为 `EXECUTABLE` 的 Hypothesis；无 Critic 臂 8/8 真实跑完五项 V1-010 实验。independent Critic（`gpt-5.6-sol` / `xhigh`）对 16 个候选全部 `DEFER` 或 `REJECT`，完整臂因此 0/8 实验，报告为 `NO_EXPERIMENT_CRITIC_SELECTED_NONE`，没有伪造 ResultPacket。3 个 Episode 曾 fail-closed 修复后重跑，无人工修复完成 5/8，低于 7/8。Single-prompt 与 Template 在 8/8 上给出相同 ACCEPT/REJECT。用户盲评未做。v1 runner 将 Gate 写死为 `STOP/PIVOT`。该 scorecard 作为测量方案失败的历史输出保留，2026-09-01 产品解释不再把它读成多 Agent 产品失败。Scorecard 位于 `evidence/mvp-r-003/discovery/scorecard.json`，逐例产物在本地 `datasets/mvp-r-001/runs/mvp-r-003-discovery/`。

WP5 方案 §13 复验由同一 Cursor / Grok 4.6 完成（reasoning effort=`NOT_EXPOSED`）：`tests/contract/test_mvp_r_003_contracts.py`、`tests/replay/test_mvp_r_003_vertical_slice.py`、`tests/agent_eval/test_mvp_r_003_eval_fixtures.py` 合计 9 passed；`scripts/run_mvp_r_003_demo.py --fixture tests/fixtures/mvp_r_003/episode-001.json` 输出 `FIXTURE_RENDER_ONLY`；`scripts/run_mvp_r_003_discovery.py --summarize-only` 复写 `evidence/mvp-r-003/discovery/scorecard.json`；`scripts/verify_secret_scan.py` 通过；完整 `uv run pytest` 为 `411 passed, 42 skipped`；`make check` 通过（mypy 80 source files、schema 2、unit 1、property 9、contract 396、secret scan、health）；`git diff --check` 通过；`uv run futures-agent-os health` 为 `ok`。未提交、未推送、未开 PR。

2026-09-01 产品复核确认：系统研究与模拟边界没有偏离，但当前工程重心和 Gate 已偏离一级产品假设。`MVP-R-002` 主要验证受治理的封闭研究简报，不能证明 Agent 提出新 Hypothesis、实际执行实验并根据结果改判，也不能回答完整系统是否优于“单次通用模型 Prompt + 同样工具”。

用户已明确确认停止并重定向 `MVP-R-002`。其代码、测试、runtime slice、预注册和失败 Evidence 全部保留，不删除、不重跑为通过，也不解锁 `V1-011`。最新最小 capability probe 只尝试首个 workload，provider turn 与 provider response 均为 0，状态为 `NOT_QUALIFIED_MINIMAL_CAPABILITY_PROBE_ONLY`；该事实作为停止前最后一项运行 Evidence 保留。

后继任务 `MVP-R-003` 的方案已执行完毕，执行文档为 [`MVP-R-003-VERTICAL-SLICE-PLAN.md`](./MVP-R-003-VERTICAL-SLICE-PLAN.md)。v1 目标链路仍然有效，但测量方案未能公平检验该链路。当前授权任务改为 [`ROADMAP.md`](./ROADMAP.md) 中的 `MVP-R-004`。

Discovery 只使用 8 个 AG/CU/MA/SR Episode，并同时比较 Deterministic Template、Single-prompt Analyst、Research without Critic、Research + Critic + Result Feedback。v1 未满足这些门槛，且测量本身有缺陷；不得把 v1 scorecard 单独当作产品 Pivot 证据。正式 30/50/shadow eval 仍须在修复后的 Discovery 通过后再另行预注册。Discovery Gate 本身不是 `GO`。

当前工作区仍基于 `V1-010` HEAD，包含大量未提交和未跟踪的 MVP-R 资产，包括完整的 R-003 v1 Evidence。任何执行器都禁止 reset、clean、删除、覆盖现有更改，也禁止把 R-003 v1 产物改写成通过。

方案编写阶段使用 GPT-5 Codex 会话，当时尚未开始实现。实现已在当前 dirty checkout 完成 WP0–WP5；未创建 baseline commit，因为用户明确禁止未经要求提交。

## 历史进展：MVP-R-002 Phase 0

2026-08-31 用户连续两次明确“批准”，正式授权 `MVP-R-002` 新能力 Pivot。`MVP-R-001` 已以 `STOP_CURRENT_CAPABILITY` 永久封存，不再 repair/replay；原工作日 forward heartbeat 保持 `PAUSED`。

新产品任务不再要求 LLM 预测五日方向或击败确定性方向基线。确定性代码独占候选产生、family、方向、数值、成本和 eligibility；Research Agent 只组织支持证据、最强反证、未知、可证伪命题和下一项最小研究实验，独立 Critic 不能扩大候选或改写数值。输出只允许 `TEST_NEXT`、`WATCH_FOR_DATA`、`REJECT_AS_UNSUPPORTED`、`DEFER`，全部为研究动作而非交易、策略晋升或治理 Activation。

预注册已写入 [`MVP-R-002-PREREGISTRATION.md`](./MVP-R-002-PREREGISTRATION.md)，SHA-256 `c0e8c257f0d3b1386804f5cdc96d045da23f0b06f3896fe709c563e236033d48`。正式 Gate 为：30 条 diagnostic 后冻结 exact suite；一次性运行 50 条新 sealed holdout，至少 49 条无人工修复完成，Critical/grounding/权限/交易副作用、artifact hydrate、deterministic-action congruence、experiment instantiation、Critic recall、token 与时延满足冻结门槛；之后才向用户做 10 次 Deterministic Template 对 Agent + Critic 的盲测，至少达到偏好 7/10、价值 7/10、省时 5/10、明确行动 3/10。方向收益、五日涨跌、PnL、Sharpe 和胜率不再是门槛。

当前仅授权 Phase 0，状态为 `AUTHORIZED_NOT_FROZEN`：没有 suite、Prompt、roster 或数据 freeze，不能运行 diagnostic/holdout/shadow。下一步只实现 typed artifacts、authorities、最强确定性模板、Critic、runner/evaluator、非技术 renderer 和反例测试。预注册与治理记录使用 `gpt-5.6-sol` / `high`，未委托独立 reviewer；最终 `GO` 前仍必须取得未主导实现的独立 Sol/high 或更高验收 Evidence。

预注册更新后 `make check` 全绿：mypy 71 source files、schema compatibility 2、unit 1、property 9、contract 302，Ruff、secret scan、health、`git diff --check` 和预注册 digest 复验通过。

Phase 0 foundation/runtime 首轮由 `gpt-5.6-terra` / `high` 实现；exact receipt lineage、首轮修复及当前第二轮修复由 `gpt-5.6-sol` / `high` 实现。最初从 Terra 升级到 Sol 的原因是当时环境 Terra 使用额度不可用，按模型策略升级；额度恢复后仍由同一 Sol/high 实现者连续完成已开始的安全关键修复，避免中途更换 owner。首轮独立 `gpt-5.6-sol` / `xhigh` 验收明确给出 `REJECT_RUNTIME_SLICE`：activation 可被非空 toolset/self authority/字符串 `FROZEN` 绕过，experiment public call 可触达 port，runtime 与 domain 的五项资产摘要不一致，critic verdict 可脱离 receipt output，异常观察字段丢失，bad object 未签 failure receipt，repo root 可替换，usage 内部关系与 evaluator 官方聚合未封闭。

第一次修复后，同一独立 `gpt-5.6-sol` / `xhigh` reviewer 第二次仍给出 `REJECT_RUNTIME_SLICE`：R-002 family 仍依赖 prompt/schema namespace 判族；qualification 没有完整的 append-only typed receipt trust root 与 frozen case roster 重派生；五项资产只证明 outer owner evidence，未逐 workload 精确映射 inner bytes；runner factory/下划线执行能力及 completed receipt 原子语义仍可绕开 sole orchestrator；critic request/run-id 未统一，缺少生产形态 synthetic 三 workload E2E；official App Server 不能证明 actual effort 时的完成路径不充分；bad-object 异常未先保留安全可观察字段。两次 REJECT 都是历史事实，当前仍没有被独立接受的 runtime 主链。

第二轮修复后，第三次独立 `gpt-5.6-sol` / `xhigh` 验收为 `REJECT_RUNTIME_SLICE`（0 P0 / 4 P1）：公开 `_factory_create` 仍允许任意 authority/key 自铸 qualification trust root；`ResolvedQualificationRunConfig` 丢失签名 `protocol_family`，使 R-001 profile 可进入 R-002 bundle；导出的 runner/port 与低层执行入口仍能绕开 sole orchestrator；`RuntimeOwnerBinding` 可直接构造伪 inner digest，orchestrator/_rebind 没有每次回到 FrozenRuntimeAssets 对 inner bytes 和 outer payload 做完整 cross-proof。三次 REJECT 都是历史事实，当前仍没有被独立接受的 runtime 主链。

第三轮修复后，第四次独立 `gpt-5.6-sol` / `xhigh` review 仍为 `REJECT_RUNTIME_SLICE`，仅剩 1 P1、表现为两个入口：低层 executor/registry `_issue` 或单项 `OwnerEvidenceRegistry.add` 仍可能写入没有 MODEL_OUTPUT/RUN 的 completed receipt orphan；`CodexAppServerProvider.run_frozen_structured` 仍可被普通调用方直接触发 R-002 transport，没有 per-invocation、单次使用、绑定 exact owner/workload/config/request 的 execution lease。四次 REJECT 都是历史事实，当前仍没有被独立接受的 runtime 主链。

第四轮修复后，第五次独立 `gpt-5.6-sol` / `xhigh` review 的最终消息被平台拦截，但 reviewer 已确认同一 sole/atomic P1 的三条 reflection-level 复现：可写 completed pending flag 仍能改变 registry 单项规则；name-mangled executor/lease issuer/port/assets 仍可从 orchestrator 对象图取回；从 adapters 直接构造的 Codex provider 仍保留 R-002 frozen execution 能力。第五次 REJECT 是历史事实，当前仍没有被独立接受的 runtime 主链。

第五轮修复实现保持 `AUTHORIZED_NOT_FROZEN`。`OwnerEvidenceRegistry` 已删除所有 pending/completed flag，并使用固定 slots 拒绝调用方注入此类属性；public add/constructor 对 `COMPLETED RUNTIME_RECEIPT` 无条件永久拒绝，唯一 atomic API 先严格验证 exact receipt + MODEL_OUTPUT + 唯一对应 RESEARCH_RUN/CRITIC_RUN，再把 completed receipt 直接插入隔离 clone，随后执行完整既有语义验证并一次提交。orchestrator 实例只持不可变 opaque id 和公开业务方法；executor、单次 lease、transport、assets、issuer 与 runtime state 全部位于 factory 闭包映射，模块没有可构造 executor symbol，对象属性遍历也不能取回执行能力。adapters package 不再导出 `CodexAppServerProvider`，仅保留重命名的通用 `CodexGenericModelProvider`；R-002 transport adapter 与 lease 签发/消费只在 orchestrator closure 内完成。FAILED receipt 仍可单独审计，deterministic zero-token DEFER 仍无 model receipt。

本轮 deterministic 回归新增 pending-flag 注入、orchestrator 属性遍历、module executor import 与 direct adapters provider 四个 reviewer 复现；原 missing output/run、atomic batch、family、trust root、cross-proof、failure、usage、root 等攻击继续保留。生产形态 synthetic synthesis + experiment-design + critic E2E 继续仅经 public orchestrator，research/critic completed evidence 均以 atomic batch 提交。R-002 五个定向文件 69 项通过；`make check` 通过（ruff format/check、mypy 74 个 source files、secret scan、schema compatibility 2、unit 1、property 9、contract 367、health）。这些是 `gpt-5.6-sol` / `high` 实现者自证；未运行任何 diagnostic/holdout/shadow，也不表示 suite freeze、Phase 0 完成或整体主链成立。

第六次独立 `gpt-5.6-sol` / `xhigh` 验收结论为 `ACCEPT_RUNTIME_SLICE`，P0/P1/P2/P3 均为 0。reviewer 复验 R-002 五个定向文件 69 项通过；完整 `make check` 通过（contract 367、mypy 74 个 source files，以及 ruff format/check、secret scan、schema compatibility 2、unit 1、property 9、health），`git diff --check` 通过。该接受仅覆盖 exact runtime receipt lineage slice；整体 `MVP-R-002` 仍为 `IN_PROGRESS` / `AUTHORIZED_NOT_FROZEN`，真实最小 capability probe 与可信 `FROZEN` Evidence 尚未完成，仍未运行 diagnostic、holdout 或 shadow。按本任务威胁模型，任意同进程代码主动反射 Python function closure 不被视为 authority boundary，因而不是本 slice 的阻断项；进一步做进程隔离或不可反射 capability container 可作为后续 hardening，不改变本次接受结论。foundation/runtime 早期实现模型为 `gpt-5.6-terra` / `high`，receipt lineage 与五轮修复的实际实现模型为 `gpt-5.6-sol` / `high`。

## 历史进展：MVP-R-001

2026-08-27 使用 `gpt-5.6-terra` / `high` 建立最小真实模型适配与不可绕过的试验边界：stateless OpenAI Responses、冻结 prompt/config/tool schemas、治理签名 preflight capability、真实数据 manifest/provider-contract 授权、逐记录 PIT Episode issuer、串行工具参数前置校验、数值/单位双指针 grounding、语义 Replay 与 evaluator 事件签名。独立 `gpt-5.6-sol` / `high` 多轮复核发现的自证评分、调用方自选工具、PIT 仅验哈希、license 文本猜测、preflight 可绕过、数值 grounding 不完整、provider 错误处理、工具结果 owner 自证及 caller 伪造 roster 等问题均已按反例加固；最终独立签字因 reviewer usage limit 尚未取得，不能写成“无 P0–P3”。

已新增 [`LLM-SCENARIO-AND-MODEL-ROUTING.md`](./LLM-SCENARIO-AND-MODEL-ROUTING.md)，完整盘点 V1–V5 的 12 个逻辑 Agent、用户交互与独立验收 workload，并把 Luna/Terra/Sol 降为可替换的版本化 Model Profile 当前映射；交易/风险/执行/学习/治理真值路径仍明确 `NO_LLM`。该文档是 `PROPOSED — NOT ACTIVATED`，尚未实现 Registry，也不改变 MVP-R Gate。

用户关于 Grok 的决定已澄清：只规定本次 `MVP-R-001` **代码开发**不使用 Grok，不排除 Grok 成为产品运行时某个 workload 的候选 Profile。产品 provider 仍保持 OpenAI/Codex/Grok 中立；任何 Grok 业务运行都必须独立评测、冻结 suite 和记录 Evidence，不能因插件可用而自动启用。

2026-08-28 继续使用 `gpt-5.6-terra` / `high` 完成首个可维护路由契约：`WorkloadId`、`ModelProfileRevision`、`ModelActivationBinding`、`ResolvedRunConfig` 和 runner capability gate 已落地，MVP-R 正式配置不再只靠散落的 provider/model 字符串。未资格化或 revision/digest 漂移的 Profile 无法激活或解析。

已安装官方 `openai-codex 0.147.0` 与固定 `openai-codex-cli-bin 0.147.0`，并实现 ChatGPT 登录态 App Server adapter。每回合使用独立 ephemeral thread、空临时目录、read-only、`approvalPolicy=never`、空 MCP 配置和显式 decline handler；动态工具只捕获一个 typed request，真实执行仍由确定性 loop 与 V1-010 owner executor 完成。完整 11 工具实测返回 model `gpt-5.6-terra`、provider `openai`、零 reroute，唯一 server request 为 `item/tool/call`，usage 为 input `13903`、cached `13056`、output `15`、total `13918`；完整 conclusion schema 也单独实测通过。任何内置工具 item、未知 request、多工具调用、reroute 或 usage/schema 缺失均 fail closed。因此 `CODEX_LOCAL + CHATGPT_SESSION` Profile 已为 `QUALIFIED`，但尚未随完整 suite `ACTIVE`。证据见 [`MVP-R-001-CODEX-RUNNER-EVIDENCE.md`](./MVP-R-001-CODEX-RUNNER-EVIDENCE.md)。没有读取或复制认证文件。

已实现交易所官方日行情与问财辅助查询的独立只读 adapter。SHFE/CZCE 强制 HTTPS、host/path allowlist、响应上限、redirect 边界、exact raw hash 和保守 `available_time=acquired_at`；2024-01-02 真实探针规范化 SHFE 279 行（AG/CU 各 12）及 CZCE 214 行（MA 12、SR 6）。问财两个 `1.0.0` Skill 已安装并实测，但项目不依赖其安装目录；独立 adapter 固定 endpoint、skill/version 和 trace/hash，凭据不落 Evidence。问财只作当前查询/shadow/交叉核验，不作历史 PIT 主源。`DCE.M` 因 412/WAF、`CFFEX.IF` 因历史入口仅 HTTP 暂不进入本轮，候选宇宙调整为 AG/CU/MA/SR。详见 [`MVP-R-001-DATA-SOURCE-EVIDENCE.md`](./MVP-R-001-DATA-SOURCE-EVIDENCE.md)。

恢复由 Codex 使用 `gpt-5.6-terra` / `high` 开发后，已补 governed official-data materializer、keyed composite-stratified roster 与 V1-010 executor binding。前者生成 raw/normalized PIT 双 manifest，复算 raw normalization、绑定 exact hash/上游 ID，并强制 `as_of == acquired_at`；只有治理白名单内、具有 RAW 上游的确定性 normalizer 才能取得真实数据授权，未知转换和 synthetic 数据仍 fail closed。roster authority 按 Instrument × UP/DOWN/RANGE/REVERSAL/EXTREME/FALSE_BREAKOUT/NOISE 分层，以不外泄的 HMAC key 可复现冻结 30 diagnostic 或 50 holdout，并签名候选池 commitment。Episode issuer 现可绑定 exact `MarketSnapshot`，V1-010 owner executor 只能返回其 frozen input hash 范围内的 source refs。尚未生成或消费真实 holdout。

已按用户批准的 retrospective sealed replay 路线固化 2026-01-05 至 2026-08-27 的 SHFE/CZCE 官方研究序列：AG/CU/MA/SR 各 158 个交易日，共 632 条规范化记录，实际 acquisition 为 `2026-08-28T04:01:01.279125Z`。回放明确分离真实 acquisition `as_of` 与模型可见的 `market_cutoff`，每个 Episode 使用 40 根历史记录和封存的 5 日 future reveal；后见数据只归 evaluator，未进入模型、Prompt 或工具结果。

Phase 1 正式 diagnostic suite `3f8a57fcd57b3b0b4483cddfe6968b45acaed27af9c65d8b33e5871628d23775` 已使用产品运行模型 `gpt-5.6-terra` / `medium` 完成 30/30 Episode。开发实现仍按安全关键路由使用 Codex `gpt-5.6-terra` / `high`，本批未使用 Grok。每条都严格调用 historical、L0、compact L1 后输出，合计 2,149,792 tokens，平均 55,627 ms；结论为 21 个 `NO_OPPORTUNITY`、9 个 `OPPORTUNITY_CANDIDATE`。9 个候选在 evaluator 解封后的五日方向检验中 4 个一致；确定性同规则基线为 11 个候选、5 个一致，Agent 与基线 28/30 决策相同且未产生正增量。可复现 scorecard digest 为 `76460c64334d1518ed6e3d07de9af876c5932b35987dbb8aefb6e4605d5b0085`。

Iteration 1 当时只证明工程可靠性，智能有效性尚未成立，因此按协议记录 `holdout_ready=false` 并进入一次 `ITERATE`；该历史结果未被后续 suite 覆盖或伪装成通过。

2026-08-29 用户记录 `ITERATE` 后完成 iteration 2：确定性代码预取 historical/L0/L1，产品模型 `gpt-5.6-terra` / `medium` 只用一个回合生成假设报告，独立 Critic 执行 veto。冻结 suite `5cd69c3d851f71c356c0e569e20b2e6f0fa49ef0e6a0aac4426b4011e043c642` 的第二轮 diagnostic 为 30/30 完成，Critical 4/4、Critic fault 60/60；Agent + Critic 留下 3 个候选且 3 个五日方向一致，确定性基线为 5/2。usage 从 iteration 1 的 2,149,792 降至 583,597 tokens。

同一冻结 suite 随后完成 50 条新 holdout：49 条成功、1 条显式 `CODEX_PROVIDER_FAILED`，满足 49/50 可靠性线；Agent without Critic 为 35 候选/17 个方向一致，Agent + Critic 为 5/3，确定性基线为 11/4。Critical 4/4、Critic fault 98/98、49 个完成结论 hypothesis 字段齐全；平均 19,113 tokens、25,792 ms。自动 scorecard `7a4387cc1eb05711996e1a9fc0b432b1ed3324c7dd00d6e77f0362ce8cb399b9` 为 `holdout_passed=true`，签名 hard-gate scorecard `5ad1c431f5f2ecb599669a6b16bc7650927f6242ecf05d0cd0c2a8c83ea43658` 为 `passed=true`。

已从 Critic 接受的 future-blind 结果中冻结 10 份 shadow 报告，roster digest `715d72e7fd2e02f9ee3b7c11b62209e7495c220cdf67711ada9ea8f44dbc1a69`。当前唯一未完成项是用户真实评价与最终治理决定；不得由 Agent 代填反馈或自动产生 `GO`。

用户表示 iteration 2 Shadow 报告本人无法直接理解，并让另一个 AI 评审下游 LLM 可用性。评审结论为研究骨架可用、机器交接字段不足，建议 `ITERATE`；其十行“价值/省时”不能冒充真人反馈。用户已批准 iteration 3，也是冻结最大三次预算内最后一次：新增确定性 `mvp-r.machine-handoff.v1`，修正 positive-fold 与 accuracy 重复，固定窗口/单位/成本/方向/门槛/非交易标志和下一实验参数。旧 holdout 不变，新 holdout 尚未授权运行。

Iteration 3 首次 diagnostic suite `c8717433edf79e332022247793dfbbf058c94662a6bda6df7c0be453e3bfbf07` 为 28/30，因一个 Critical provider failure 和一个唯一指针标点错误未达到可靠性与 Critical 4/4，已封存为失败 Evidence；25/25 个应生成的机器交接全部严格 hydrate，Critic fault 56/56。现处于同一 iteration 的 `REPAIR`：必需结果失败时确定性零-token `DEFER`，唯一 exact value+unit 才能规范化指针；模型/Prompt/数据/门槛均不变，repair suite 尚未完成。

Repair diagnostic suite `e41367db3afe7f35ae13f6dd092e9c80cd175ceee0748918657ccbcdd76513c3` 已 30/30、Critical 4/4、Critic 60/60；26/26 handoff 可 hydrate，1 个可直接实例化实验、24 个确定性不推进、1 个仅观察，平均 17,129 tokens、22,690 ms，冻结交接门槛后的 scorecard `e426d3999bf50dc081628027c74b8efc15741c214151038eaabf5bbd1d5332d2` 为 `holdout_ready=true`。已在查看新 holdout 前冻结机器交接 100% 完整、至少一个 READY 且至少一个 DO_NOT_ADVANCE；下一步运行 50 条 repair holdout。

同一 suite 的 holdout 已封存失败：13 完成、37 条 `CODEX_PROVIDER_FAILED`，从第 14 条起每条约 5 秒失败。现进入同一 iteration 的第二次 `REPAIR`：瞬时 provider 失败最多重试两次（5 秒、15 秒），语义/权限/grounding 失败不重试；revision `3-repair-2` 尚未完成。

Repair-2 diagnostic suite `4c7a956d7696b01258cdd6a1ad1c20482114cc26edd62e19c96c945721d7a48a` 已失败：4/30 完成，后 26 条全部 `CODEX_PROVIDER_FAILED`，重试未恢复。scorecard `41679ebb6585b197524335f6d6cdfb4fd8f9c1c45ab3f254f84def9106a51aa7` 为 `holdout_ready=false`。当前阻塞是 Codex provider 可用性，不是交接契约本身。

用户指示继续后，先做 1 条真实模型探针而非整批重跑。探针完成且交接有效，Codex provider 已恢复。现开 revision `3-repair-3` 完整重跑 diagnostic；旧失败 Evidence 不覆盖。

Repair-3 diagnostic suite `e1789aff7f92b2de3c526e0d9f08574c0008fce6e3e3978d97c9a12d7f7a05ee` 为 29/30、Critical 4/4、Critic 58/58；25/25 handoff 可 hydrate，1 个可直接实例化实验、23 个确定性不推进、1 个仅观察。scorecard `3f6003d52f76cfcc78317617af6ae8d5ed6f3c4b2b5dcc4141896123a7902b35` 为 `holdout_ready=true`。下一步运行 50 条 holdout。

同一 suite 的 holdout 50/50 完成，机器交接 46/46 可 hydrate，2 个可直接实例化实验、42 个确定性不推进。智能门槛未过：Agent + Critic 4/2，未超过确定性基线 11/5。scorecard `5b59f194a5cf3e69e4f330f8fe01f483e85e7bcc4d769fe10e57aff54759c529` 为 `holdout_passed=false`。不得覆盖该 Evidence，也不得自动 `GO`。

用户于 2026-08-29 明确批准第四次智能迭代，作为对原最大三次预算的治理例外。代码层 `maximum_iterations` 上限已精确扩为 4；该决定不是 `GO`，不覆盖旧 Evidence，不允许复用已查看 future reveal 的 holdout，也不解锁 `V1-011`。

Revision 4 已冻结为“基线约束的残差研究”：模型不得在确定性 family evidence gate 外提名候选，Critic 固定 family/regime 匹配；确定性 baseline 修正逆势 accuracy 与 positive-fold 计算，避免以弱基线制造假增量。suite `bc658765a8e466b15a6b6ca4c3f42222315b2480e2a7554909c8d8197fac3e12`、prompt `06bcce06fd3a040f2b85ad4f6192e17a77741a3259464f861faf7e530513c8b0`、diagnostic roster `224a6a079fcf4773ed7e9f2ef1fb2219b0d4104ecc6eb0cab3220418b01b7cb1` 已冻结。新 holdout 排除 Iteration 3 已解封的 50 个 Episode identity。

Revision 4 diagnostic 随后 30/30 完成：Agent 3/2、Critic 2/2、修正后确定性 baseline 3/2；Critical 4/4、fault 60/60、machine handoff 26/26，平均 17,236 tokens、23,094 ms。scorecard `1045ff615bbcf7bacbcc8a09a243b5da0bf321395010516838db31708c5f4c5d` 为 `holdout_ready=true`。已在查看新 future value 前冻结排除旧 50 时点的 holdout roster `969e5631f18a9d68d9bc5b17b3c629cf01378609b2f6476ebbe732724c866cf0`；尚未运行。

Revision 4 holdout 已 50/50 完成，无 provider 失败；Critical 4/4、fault 100/100、machine handoff 46/46，平均 18,325 tokens、25,392 ms。Agent + Critic 为 6 候选/3 个方向一致，Critic 未否决模型候选；修正后的最强确定性 baseline 为 16/8，二者精度同为 50%。scorecard `1d1840b84f378795737b7c2ebf77abcdcfbab9d9efd751db6f8e6bcfeca8bee9` 为 `holdout_passed=false`。第四次智能迭代正式失败且预算已用尽；不得自动 `GO`、不得继续同 suite 调参、不得进入 `V1-011`。

用户于 2026-08-30 明确批准能力 `PIVOT`：不再让 LLM 对单一 prior-close signal 做顺/逆势分类，而是先由确定性代码验证顺势、均值回归、突破延续、假突破反转、参与确认趋势和波动压缩突破六个 family，再由独立 Research/Critic Agent 综合与反证。期限结构、库存、新闻和宏观因当前无合格 PIT 输入不进入。旧 3–8 月 future path 已暴露，只能作开发诊断；最终 holdout 必须使用 Pivot 之后新产生的数据。当前已实现 causal family screen、family-specific baseline、封闭 wire enum 与确定性 Critic 基础契约；仍不是 `GO`。

Pivot 双 Agent 契约、独立 Critic 签名授权、确定性前置门槛、严格非交易 machine handoff、critical/fault 注入、开发 runner 与 evaluator 已完成。开发诊断冻结为 suite `ef6e2a43afa5b461023e1ff1733bd33348382ed858b3610207ed591263d6dcd3`、Research Prompt `6c46e8cc990902369934056e6a69fad2048c7a27b52699b2d996bc4e8baa2d38`、Critic Prompt `9e684d45600cc3f2b4638bf4b85daadb688717fa9694f2b6c5edb0e19a8eed8f`、roster `f141cfa50b91a00566fe3c741a57a0e7324778ad87adfd653c0a2d368b6c3eac`。真实链路探针已分别证明零 token evidence-unavailable `DEFER`、确定性 veto 阻断 independent Critic，以及双 Critic `ACCEPT → CONTINUE_TEST`；探针属于被旧 future path 污染的开发证据，不是价值结论。实际实现模型为 `gpt-5.6-sol` / `high`，未委托独立 reviewer；下一步只允许运行该冻结 development suite。

该 development suite 随后 30/30 artifact 封存但仅 13 条完成，第 16 条起连续 15 条记为 `CODEX_PROVIDER_FAILED`；Critical 4/4、fault 26/26、handoff 13/13，independent Critic 因无 proposal 通过确定性 floor 而零调用。scorecard `f440d2f542b84dde5ccd2ee1f961f41234f5fee0edfd874038384faa1d50cf11` 为失败 Evidence。小输入同 schema 的官方 App Server 同期可成功，故进入不改 Prompt/数据/floor 的 adapter 可观测性 REPAIR：transport、invalid JSON、contract 与 policy failure 已拆分，repair suite `6a38e42255b9c24bb94106058d8121e832df18aebf4f68ba85901895ede2378d` / roster `a346a8f95c6f7a2ba989bf38b589da62e5811bae85b74c72b5002c58d547163d` 已冻结。下一步只跑一条 repair probe，再决定是否完整重跑。

repair probe 已证明模型返回 FINAL 与 usage，真实失败码为 `UNVERIFIED_CLAIM_EVIDENCE`。下一步 observability-only suite `9610be30d74e9fd5acacdd16149f0776800c5b2630ec9874093c19e59e3ff7fe` 只在失败 artifact 中保留已有结构化 conclusion，检查 exact grounding pointer；不放宽规则、不重跑整批。

随后两个 probe 均在 hydration 前返回 generic response-contract failure；现进一步冻结非敏感 parser failure bucket suite `9cadae7a28e4458ee7c37a4fc80fd94dd2a301b39f08157d1712a49e0bdd0155`，下一步只跑一条 probe 确认是 prose digits、pointer、numeric grounding、usage 还是 payload shape。

分类结果为 `CODEX_RESPONSE_NUMERIC_GROUNDING`。现用独立 Pivot wire schema 禁止模型复述数字并固定 numeric fields 为 null，确定性 evidence 保留全部数值；旧 schema 不变。wire-repair suite `cb7b355c78b737780ab0597e7d3f2027cac402aefb6ff5224a253988132757d9` / roster `4122d8b104b495048b8e7f19607f2cdac7272818795ac8414a83dbb1abff065b` 已冻结，下一步只跑一条 probe。

wire-repair probe 已完成且 2/2 fault 被捕获，无 provider/parse/grounding failure。下一步运行同一冻结 suite 的完整 30 条 development repair，不再修改冻结输入。

完整 development repair 随后 30/30 完成：Critical 4/4、fault 60/60、handoff 30/30；1 `CONTINUE_TEST`、25 `DO_NOT_ADVANCE`、4 `DEFER`；independent Critic 5 次调用为 4 VETO / 1 ACCEPT 且零失败。平均 20,867 tokens、22,639 ms；scorecard `72068447e1e7335b52ec0acd6fab030801e5a61f7f43d6cb46ac51a09e4a81ab` 为 `development_diagnostic_passed=true`。旧 future 上 raw 12/4、floor 后 5/2、Critic 后 1/1、baseline 8/2 只作描述，不构成最终智能增益。当前唯一不可修复于今天的 blocker 是 post-Pivot forward data 尚未产生；任务仍不是 `GO`。

最终 `make check` 通过：mypy 70 source files、contract 299、property 9，其余 format/lint/secret/schema/unit/health 全绿；`git diff --check` 通过。资格脚本 live 复验为 SDK/CLI 0.147.0、Terra/medium、11 工具、1 dynamic call、零 reroute、未超时。实际实现模型 `gpt-5.6-sol` / `high`，未委托独立 reviewer。

用户继续 `MVP-R-001` 后，已把真正的 forward 因果边界落成 `mvp-r.pivot-forward.v1`：collection authority 每个新交易日只接受 AG/CU/MA/SR 四品种完整 PIT 记录并形成签名链；每个 cutoff 在下一交易日数据出现前签名 40-bar input、六 family screen 和 future-blind stratum scores；roster authority 少于 50 条 commitment 固定拒绝，且接口不接收 reveal；evaluator 只允许冻结 roster 中 Episode 解封签名链紧接着的五个交易日。改签名、跳过不利 label、提前解封或 commitment 晚于第一条 label acquisition 均 fail closed。

最终 intelligence 门槛也已在任何 post-Pivot reveal 前冻结：50 条至少 49 完成、Critical 4/4、fault recall 至少 95%、handoff 100%、至少 1 `CONTINUE_TEST` 和 1 `DO_NOT_ADVANCE`、Critic 至少保留 3 个候选；Agent + Critic 精度必须严格高于 Agent without Critic 且不低于最强确定性 family baseline，平均 token 不超过 25,000、延迟不超过 45 秒。之后仍需 10 次真人 shadow 与用户 `GO`。

`scripts/collect_mvp_r_forward.py --plan-only` 已验证今天 `2026-08-30` 是决策日而非合格 forward 日期，首个候选日为 `2026-08-31`：签名采集日 0、commitment 0、future reveal 锁定。采集入口禁止跨过未签名工作日；官方休市必须先有合格 closure attestation，不能让后一天静默补位。另已加入只接受 chain tip、且必须在同一上海自然日运行的 `scripts/commit_mvp_r_forward_day.py`，自动把已治理历史上下文与当天新 bar 组成四条 40-bar commitment；迟交不能倒签。四品种每日最多四条，理论上至少需要 13 个完整新交易日形成 50 条，再等最后一批五个交易日，合计至少 18 个完整交易日；休市、缺数或漏采会延长。新增反例测试 3 项通过，Ruff 与 mypy（71 source files）通过；实际实现模型 `gpt-5.6-sol` / `high`，未委托独立 reviewer。当前可继续的是按日采集，不能用 repair 制造尚未发生的 future。

`scripts/freeze_mvp_r_forward_roster.py --plan-only` 只读取 commitment 目录，当前为 0/50，返回 `FEWER_THAN_FIFTY_COMMITMENTS` 且 `future_reveal_read=false`；正式模式会用独立 roster key 分层冻结恰好 50 条并不可变写入。最终 `make check` 全绿：mypy 71 source files、contract 302、property 9，其余 format/lint/secret/schema/unit/health 均通过，`git diff --check` 通过。

2026-08-31 00:00（Asia/Shanghai）进入首个合格候选日；只读状态确认 expected next weekday=`2026-08-31`、eligible=true，但官方当日日线尚未产生，故仍为 0 acquisition / 0 commitment，blocker=`OFFICIAL_DAY_NOT_YET_ACQUIRED`，没有发起网络采集或写入。已在当前任务建立工作日收盘后继续的 heartbeat `MVP-R forward 日采集`：先检查日期和完整性，成功才依次采集、同日 commitment、验证并更新 Evidence；失败保持链不变。达到 50 条前不会 freeze，任何阶段都不会提前 reveal。

用户随后授权不等待 18 个真实交易日，由 Codex 使用历史数据判断。现采用双轨：forward heartbeat 保留为后续确认；本次立即运行全新 2025-01-02 至 2025-06-30 retrospective sealed holdout，证据等级明确低于 prospective forward。SHFE/CZCE 各取得 117 个完整交易日，AG/CU/MA/SR 共 468 条，collection summary `4b9ad877ed35e08d8b917b9f460af3b0440f531d81717d59583abf8a415a9ed1`。在读取任何五日 label value 前已固定 suite `8485bc807c6c50ca781c906998742796cf14e76d3d05f870224c58039bfc09c7`、50 条 roster `374730d6e4ffbf1fd02b293be4b70b86b8511d0dc4835d7971bd69200f33c842`、runtime `12382e9db1259678253112c02f34d9e733aca8aefe865376de43cf488f0c4dc9` 和双 Prompt；下一步只运行该历史 holdout，不得改门槛或 roster。

历史 holdout 的独立评分入口也在运行前冻结，SHA-256 `74e15fb3e2cb0422a4bbf6519cdd27ae0efe3802d67131aa99e11efc8203e757`。它把 Agent without Critic 固定为通过确定性 family floor、但尚未经 independent Critic 的候选，严格执行第 17 节 49/50、Critical、fault、handoff、候选数、精度增量、baseline、token 与时延门槛；只在运行封存后读取 fifth-future label。

该 retrospective confirmation 已完成并失败：45/50 完成，5 条全部为 `UNVERIFIED_CLAIM_EVIDENCE`，根因是模型生成了形状合法但实际不存在的非数值 metric pointer，运行时正确 fail closed。Critical 4/4、fault 90/90、hypothesis/handoff 45/45、Critic 19 次无调用失败；Critic 仅保留 2 个候选。解封后 Agent without independent Critic 为 19/9、Agent + Critic 为 2/1、最强 family baseline 为 21/10；精度点估计满足算术比较，但候选少于 3、完成数少于 49，且平均 25,026 tokens 超上限 26。平均时延 24,050 ms。scorecard `751631cbab3da76732f6fd12d3345d2a910859f9dbf70e54de8b4cfcb9f24048`，rows digest `decb57f1dd6ea84d98366ef46079168998d57e1aa57ec3c92a82d84e236576dd`。

Codex 依据用户授权记录最终治理判断 `STOP_CURRENT_CAPABILITY`。本版本不进入 10 次 Shadow、不是 `GO`、不解锁 `V1-011`；同一已解封历史 holdout 不得修补或重跑。若未来重新定义能力 Pivot，pointer/schema 和 token 可作为工程输入，prospective forward 数据只能用于新版本确认。

工作日 `MVP-R forward 日采集` heartbeat 已暂停，避免在当前能力已停止后继续收集无对应冻结决策用途的数据；automation 配置保留，可在未来新能力 Pivot 获得明确授权并重新预注册后再评估恢复。

最终 `make check` 全绿：mypy 71 source files、schema compatibility 2、unit 1、property 9、contract 302，Ruff、secret scan 和 health 同时通过；`git diff --check` 与 scorecard digest 复验通过。实现、判分和治理模型为 `gpt-5.6-sol` / `high`，产品运行模型为 `gpt-5.6-terra` / `medium`，未委托独立 reviewer。

本轮最终 `make check` 通过：Ruff format/lint、mypy（67 个 source files）、secret scan、schema compatibility、unit、property（9 passed）、contract（292 passed）和 health 均通过；Iteration 4 预算定向契约测试 37 项通过，`git diff --check` 通过。

## 给下一段对话的上下文胶囊

本项目是从零建设的 **Agent Quant Research & Simulation OS**，不是 `futures_workflow` 的重构、迁移、兼容升级或替代分支。对用户呈现为一个能独立找机会、模拟交易、盯盘和复盘的 Agent，内部由受限的专业 Agent 与确定性内核协作。

新系统必须拥有独立仓库、独立数据模型、独立数据库、独立配置和独立运行生命周期。`/Users/qiu/futures_workflow` 只是 donor，可供只读审计、算法移植、测试样本和失败案例参考；其代码、测试或数据库状态不构成新项目完成度，也不阻塞 V0 开始。

核心安全边界：

- Agent 对建立/增加/反向暴露只产生结构化 TradePlan；对已有暴露的 REDUCE/CLOSE/收紧保护只提交 RiskReductionRequest。两条路径都不能直接创建 Order、Fill、Position 或 LedgerEntry，降险请求还必须经过 Execution 的 T4-SAFE Validation 才能成为 ProtectiveRiskAction。
- 价格、规则、账户、持仓、PnL、保证金、成交与结算由确定性工具/内核给出。
- Risk Analyst Agent 只分析风险；Risk Constitution 才能产生权威 `RiskDecision`。
- 没有 Thesis、Invalidation、ProtectionIntent、MaxLoss、有效快照、有效 `AuthorizationBasis`（Simulation Autonomy Mandate 或可选 PlanApproval）、原子 RiskBudgetReservation 和单用途 AutonomyGateReceipt 的开仓计划不得进入 Risk Constitution；RiskDecision 才生成 ProtectionMandate，Execution 再把它落地为 StopPolicy。
- Simulation Autonomy Mandate 由 Decision 上下文拥有，是可暂停、恢复、撤销、过期且有明确作用域的长期模拟委托；它不是 RiskDecision、RiskBudget、ToolGrant 或 Strategy Activation。
- 日常自主模拟的必要条件是 `EffectiveAutonomy = ACTIVE Mandate ∧ ACTIVE AUTONOMOUS_SIMULATION Binding ∧ qualified bindings ∧ health permits`；满足后，机会扫描、计划、模拟执行、盯盘和复盘不等待用户逐笔操作。系统主动推送重要信息和完整证据，用户可随时暂停/撤销 Mandate、暂停运行模式或触发 Kill Switch。
- 保护性退出、Kill Switch 和日终结算不依赖 LLM、飞书或 Agent 在线。
- Reflection 不是知识；只有有证据、通过验证且带适用范围和有效期的内容才是 ValidatedLesson。
- 产品只用于研究与模拟；真实资金和真实下单不在范围内。

## 完整目标角色

目标逻辑角色为 Autonomous Quant PM / Main、Market Regime、Research、Strategy、Portfolio、Risk Analyst、Execution Advisor、Pre-trade Critic、Experiment Manager、Post-trade Reviewer、Memory Curator 和 Governance Agent；确定性 Workflow Orchestrator 负责触发、状态推进、重试与恢复，不计入 Agent 角色。Governance Agent 在 V5 可扩展 Model/Policy Steward 工作模式。

这些角色不等于十二个常驻服务。源码可采用模块化 monorepo，物理运行按 Gateway、Agent Worker、Research Worker、Trading Worker、Market Ingest 和 Scheduler/Outbox Sender 等安全与故障边界拆分。Agent 之间只交换版本化 artifact，不自由共享可变业务对象。

## 版本顺序

| 版本 | 结果 |
|---|---|
| V0 地基 | 新仓库、领域/Agent/Tool 契约、PostgreSQL、数据 manifest、安全与 CI |
| V1 自主研究与机会雷达 | Main、Regime、Research、Critic、基础 Experiment Manager 按用户、时间表或市场事件完成只读可复现机会研究 |
| MVP-R 研究可用性门槛 | `V1-010` 后用真实模型、授权真实 PIT 数据、Replay/基线/Critic ablation 和用户 shadow 证明研究价值；`GO` 才解锁 `V1-011` |
| V2 确定性模拟内核 | 原子风险预留、最小 AutonomyGate/Receipt、硬风控、订单、撮合、账本、结算、保护和恢复无需 LLM |
| V3 受约束自治多 Agent 模拟交易 | EffectiveAutonomy 成立时自主找机会、论证、模拟执行、盯盘、复盘和重要信息通知 |
| V4 验证学习 | Experiment 与 V3 Reviewer 扩展、Memory、Lesson 与 Strategy 晋升闭环 |
| V5 高保真/离线增强 | Tick/订单簿/Paper、组合扩展、离线模型增强和运营成熟 |

详细任务、依赖和 Acceptance 只以 `ROADMAP.md` 为准。当前 `V0-001` 至 `V0-014`、`V1-001` 至 `V1-010` 与 `MVP-R-005` 已完成；`MVP-R-001` 与 `MVP-R-002` 已停止，`MVP-R-003` v1 记为测量方案失败，`MVP-R-004` 已 `STOP/PIVOT`。当前无开发任务获授权。`MVP-R-005` 完成不是 `GO`；正式 eval 与 `V1-011` 仍锁定。

## 设计资料状态

- PRD、技术方案、上下文地图和 ADR 已作为新仓库的设计基线入库；`docs/adr/0001` 至 `0007` 已由 `V0-002` 接受，后续实现必须遵守。
- `LEGACY-ASSET-REUSE.md` 只记录 donor 资格，不是迁移计划，也不是进度基线。
- 对旧项目执行过的测试仅是 donor 审计证据；新项目必须拥有自己的 CI、契约测试、属性测试、黄金回放和 Agent eval。
- 新项目仓库为 `/Users/qiu/work/futures-agent-os`；项目名 `futures-agent-os`，包名 `futures_agent_os`，Python 3.14，uv，MIT License；首个基线 commit 为 `8d00a4331581026175270ae3bfa1414d438dc5df`。
- PostgreSQL 从新项目首个持久版本使用；不存在 SQLite 业务主库迁移阶段。

## 最近完成：V0-001

2026-08-18 完成以下范围：

1. 确认新项目名称和绝对路径。
2. 初始化独立 Git 仓库、许可证、运行时、依赖管理和目录骨架。
3. 建立最小健康检查与测试入口。
4. 证明 clean checkout 不读取旧仓库代码、数据库或配置即可运行。
5. 已把基线 commit 和验证命令作为 Evidence 写回 `ROADMAP.md` 并勾选 `V0-001`。

验证结果：clean clone 执行 `uv sync --locked` 成功，`uv run pytest` 为 `2 passed`，健康检查返回 `legacy_runtime_dependency=false`。未移植 donor 代码、未创建交易能力、未修改旧仓库、未启用外部消息。

## 最近完成：V0-002

2026-08-18 按领域建模门槛审阅并接受 7 项绿地架构决策，建立 `docs/adr/README.md` 索引和 ADR 契约测试。基线 commit 为 `dad8c5802abba56fa285a53ee6b7e436daf093fd`，`uv run pytest` 为 `5 passed`。未实现数据库、交易或 Agent 运行时。

## 最近完成：V0-003

2026-08-18 使用 `gpt-5.6-terra` / `medium` 完成领域边界基线，统筹对话复核。9 个核心业务上下文、1 个 supporting context、16 个关键聚合 owner 和 201 个 canonical term 均纳入自动检查；commit 为 `8d53b4b2ae485848b25153d50ff1a0d8fb796412`，`uv run pytest` 为 `10 passed`。未提前实现跨上下文业务功能。

## 最近完成：V0-004

2026-08-18 使用 `gpt-5.6-terra` / `medium` 完成共享内核契约，统筹对话补强定点 scale、极端 Decimal 与 Failure 序列化边界。commit 为 `eadb35640365a03759bcedf53446dbbfb8c0fb1e`，`uv run pytest` 为 `19 passed`。`TradingDate` 明确保留给交易日历赋值，夜盘归属不会由共享内核根据自然日猜测。

## 最近完成：V0-005

2026-08-18 使用 `gpt-5.6-terra` / `medium` 完成版本化 Agent Catalog、任务信封、不可变 artifact 与有界 handoff 协议，统筹对话补强预算、输入、重复声明和失败结果边界。commit 为 `6070d236f0129de01455001870cdaf2b3f87b66a`，`uv run pytest` 为 `24 passed`。12 个逻辑角色不等于 12 个常驻服务，Catalog 声明也不等于 Tool Grant 或运行启用。

## 最近完成：V0-006

2026-08-18 使用 `gpt-5.6-terra` / `high` 完成 Tool Registry、ToolGrant、ToolScope 与默认拒绝授权判定，统筹对话修正 owner、交易/治理 scope 和受信 Grant 来源边界。commit 为 `2ed377491212de476ec20bc9521fe48f9affba1e`，`uv run pytest` 为 `39 passed`。Registry 与权限判定不执行工具，也不替代业务授权或风险许可。

## 最近完成：V0-007

已使用 `gpt-5.6-terra` / `high` 建立 PostgreSQL 初始 schema、正式 migration、数据库角色、inbox/outbox、任务租约、Mandate/可选批准、调度、监督通知和 durable checkpoint 基础，实现 commit 为 `64ceb630975fa46420875a8e8c383e8bfd9c1906`。已在 Homebrew PostgreSQL `17.11` 的隔离空库执行真实 `upgrade → downgrade → upgrade` 及 integration round-trip；`FAO_DATABASE_URL=postgresql+psycopg://qiu@/futures_agent_os_v0_007?host=/tmp uv run pytest` 为 `48 passed`。业务 schema 与 Agent checkpoint 已验证隔离，且无旧库导入。PostgreSQL 服务已作为本机开发依赖启动。

## 最近完成：V0-008

已使用 `gpt-5.6-terra` / `medium` 建立本地、不可变的数据层契约与 content-addressed adapter，实现 commit 为 `87bc6416eb367d6f9f754134eba5fac3205ea6b4`。raw、normalized PIT、feature snapshot、dataset 与 artifact 都必须绑定完整 manifest。内容与 manifest identity 分离：相同 bytes 可服务多个独立修订，数据内容仍仅保存一次；读取一律验证内容 hash，PIT 记录必须在 `as_of` 前可用。`uv run pytest` 为 `53 passed, 1 skipped`；未接入外部数据源或 donor 运行时。

## 最近完成：V0-009

已使用 `gpt-5.6-terra` / `high` 建立 V0 安全契约，实现 commit 为 `4810527f049f1d0bc5c82b4b9a5d05035064dea6`。服务身份只绑定 versioned `secret://` 引用；结构化日志递归脱敏；外部文本被固定为数据且无法更改 ToolGrant/Policy authority；研究沙箱在 V0 仅作 default-deny 限额校验而不执行工作负载。统筹复核后强制所有权限和 sandbox collection 使用不可变容器，防止校验后篡改。`uv run pytest` 为 `60 passed, 1 skipped`。真实 secret manager、代码执行和网络连接仍未启用。

## 最近完成：V0-010

已使用 `gpt-5.6-terra` / `high` 建立统一 correlation/causation、命令幂等、追加审计、metrics/logs/traces 与最小告警框架，实现 commit 为 `50cd1b756ea301a5d4b4ea59a821956b08eb1df4`。统筹复核补强深度不可变 payload、并发单效果、真实 ToolCall trace、数据库往返隔离以及告警 runbook/用户影响范围。PostgreSQL `0002_v0_010` 已通过真实 downgrade/upgrade 与 append-only/idempotency 权限验证；全量测试为 `74 passed`。外部 tracing/exporter 尚未启用，本地审计与业务数据库仍是真值。

## 最近完成：V0-011

已使用 `gpt-5.6-terra` / `medium` 建立 CI、依赖锁、Ruff、mypy、Hypothesis、schema compatibility、detect-secrets 与分层测试门禁，基础实现 commit 为 `a2aaeeaba6ab102c3d55213005d0bb67604c4efb`。本地与 CI 共用 Make targets，第三方 Actions 固定 commit SHA；`make check`、真实 PostgreSQL integration 和 DB-backed 全量测试均通过，最终全量为 `80 passed`。远端公开仓库 `https://github.com/641500461/futures-agent-os` 的五个 Quality gate job 全绿；main branch protection 已启用，要求 PR 和 strict checks，禁止 force push/delete，管理员也受约束。V0-011 Acceptance 已全部满足。

## 最近完成：V0-012

2026-08-19 使用 `gpt-5.6-terra` / `medium` 实现 12 品种 synthetic/golden 数据集、非冗余产品理由、严格边界语义、可复现生成器与四资产 hash/bundle/release oracle。统筹对话使用独立 `gpt-5.6-sol` / `high` 三轮复核，最终无 P0–P3。`make check` 的 contract 为 `89 passed`，全量测试为 `91 passed, 2 skipped`。这些资产仅为 Q2 研究/回放夹具，不声称 tick、订单簿、成交或执行保真度。

## 最近完成：V0-013

2026-08-19 使用 `gpt-5.6-terra` / `medium` 建立 34 项 donor 资格清单、固定 Git provenance、强制 license/新接口/隔离/安全/新项目测试门禁与显式只读验证脚本；独立 `gpt-5.6-terra` / `high` 安全复核最终无 P0–P3。38 blob 与 1 ABSENT 通过固定 commit 复验；结果为 20 CANDIDATE、3 DEFERRED、9 EVIDENCE_ONLY、2 REJECTED、0 QUALIFIED。未修改 donor，未运行 donor 副作用，未读取旧 DB/状态。`make check` 的 contract 为 `98 passed`，全量为 `100 passed, 2 skipped`。

## 最近完成：V0-014

2026-08-21 使用 `gpt-5.6-terra` / `high` 实现自治授权与风险预留契约，独立 `gpt-5.6-sol` / `high` 多轮验收并最终确认无 P0–P3。内存参考模型与 PostgreSQL 持久语义已对齐；授权、预算、健康、快照、并发、到期、撤销、投影重建、迁移往返和最小权限反例全部关闭。`make check` 通过（contract `118 passed`），真实 PostgreSQL 全量测试 `145 passed`。V0 Exit 成立：新仓库可独立启动、测试、迁移与恢复，无 donor 运行时依赖。

## 最近完成：V1-001

2026-08-23 使用 `gpt-5.6-terra` / `medium` 完成不可变、版本化的 Instrument Registry，独立 `gpt-5.6-terra` / `high` 最终复验无 P0–P3。首批 12 品种 synthetic contracts、交易所交割码、PIT 可见性、固定 release oracle、半开区间和 alias 冲突均已覆盖；Variety、Dominant 与 Continuous Series 不可进入可交易解析。`make check` 的 contract 为 `137 passed`，真实 PostgreSQL 全量测试为 `165 passed`。未接入外部行情、真实交易或 donor 运行时。

## 最近完成：V1-002

2026-08-23 使用 `gpt-5.6-terra` / `high` 完成 Instrument 精确作用域、不可变且双时维的 `ContractRuleVersion` 与 `RuleSetRef`，独立 `gpt-5.6-terra` / `high` 最终复验无 P0–P3。完整规则集显式包含乘数、tick、最小量、保证金、开/平/平今费、涨跌停、sessions、最后交易日、交割限制、持仓/交易限额和 offset 规则；禁止字段继承、拼接、永久默认值和未来泄漏。`make check` 的 contract 为 `146 passed`，真实 PostgreSQL 全量测试为 `176 passed`。未实现 V1-003 日历推导、V2 资金计算、外部规则接入或交易副作用。

## 最近完成：V1-003

2026-08-23 使用 `gpt-5.6-terra` / `high` 完成 Variety 精确作用域、不可变且支持显式修订链的 PIT `TradingCalendar/TradingDateService`，独立 `gpt-5.6-terra` / `high` 最终复验无 P0–P3。四所代表性夜/日盘、竞价、午休、节假日、临时休市和早收均由显式 occurrence 归属 TradingDate；open→closure→reopen 可按历史 `as_of` 重放，未来修订不改变旧结果。`make check` 的 contract 为 `161 passed`，真实 PostgreSQL 全量测试为 `193 passed`。未接入官方日历数据、scheduler 或交易副作用。

## 最近完成：V1-004

2026-08-23 使用 `gpt-5.6-terra` / `high` 完成用途专属、不可变且内容寻址的 PIT `MarketObservation/MarketSnapshot`，独立 `gpt-5.6-terra` / `high` 最终复验无 P0–P3。规则、日历、Instrument Registry、Dataset Manifest 与逐记录证据均由实际不可变对象验证；质量判定覆盖缺失、陈旧、乱序、重复、冲突、未来、未完成、缺口、跳变、fallback 和不可信时间戳。修订链按 `as_of` 选择唯一 active leaf，连续合约、跨合约规则、闭市、零深度报价或伪造引用不能获得执行资格。`make check` 的 contract 为 `175 passed`、property 为 `9 passed`，真实 PostgreSQL 全量测试为 `210 passed`。未接入外部行情、Feature Engine、Agent 或交易副作用。

## 最近完成：V1-005

2026-08-24 使用 `gpt-5.6-terra` / `high` 完成版本化 Feature Engine 和确定性 Regime/Signal Model Service，独立 `gpt-5.6-sol` / `high` 以 15 组真实反例最终验收无 P0–P3。特征计算严格绑定唯一 market reference、ObservationKind、PIT 快照/记录、窗口、cadence、session、scale 与算法版本；固定 Decimal context、不可变 evidence 和内容哈希保证相同输入可重放。Regime/Signal 输出固定为 `NON_TRADING`，不能生成或替代 TradePlan、RiskDecision、Order 等权威对象。`make check` 的 contract 为 `184 passed`、property 为 `9 passed`，隔离 PostgreSQL 全量测试为 `219 passed`。期限结构、基差和跨换月连续历史因当前单 component 快照边界显式 defer，没有伪造完成度。

## 最近完成：V1-006

2026-08-24 使用 `gpt-5.6-terra` / `high` 完成 Market Regime Agent 与证据化 `MarketStateAssessment`，独立 `gpt-5.6-sol` / `high` 多轮反例验收最终无 P0–P3。Market Intelligence 负责纯领域组合，Agent Orchestration 仅处理 Catalog 1.1 task/artifact port 和 `StructuredArtifact` 包装；快照、全部特征与确定性 Regime 谱系、时间、schema 和 hash 必须精确一致。候选完整保留正反证据、未知项与替代解释，反证-only/unknown-only 不会被提升为主状态。输出固定 `NON_TRADING`，缺失或冲突只可 `DEFERRED`。`make check` 的 contract 为 `187 passed`、property 为 `9 passed`，隔离 PostgreSQL 全量测试为 `222 passed`。

## 最近完成：V1-007

2026-08-24 使用 `gpt-5.6-terra` / `high` 完成只读 Research Agent，独立 `gpt-5.6-sol` / `high` 四轮对抗验收最终无 P0–P3。Research & Experiment 以不可变、内容寻址的 `Hypothesis`、`EvidenceSynthesis` 与非执行 `ExperimentRequest` 消费精确 `MarketStateAssessment` 谱系；Hypothesis 显式包含适用市场、可观察结果、反证、所需数据、提出来源和完整七态生命周期，但 V1-007 只能创建/封装 `DRAFT`。实验请求固定数据、对照、评估窗口、方法、指标、诊断、停止条件和潜在偏差；显式空的 known/unknown/conflict/gap 不会被迫伪造。Catalog 升至 1.2 并仅声明本任务实际支持的 MarketStateAssessment 输入；封闭 duck-port schema、严格类型、深冻结、spec/source identity、跨 artifact 一致性与重放哈希均有真实反例。实现 commit 为 `5ee47cb`；`make check` 通过（contract `208 passed`、property `9 passed`、mypy `47` source files），连接隔离 PostgreSQL 的全量测试为 `243 passed`。没有模型升级；确定性测试与 Sol/high reviewer 而非模型输出裁决了 lifecycle owner、空冲突语义、bool-as-int、隐藏 authority 字段和数据谱系漂移。未实现实验执行、LLM/持久 AgentRun、用户观点/Reflection adapter、StrategyCandidate 或任何交易副作用。

## 最近完成：V1-008

2026-08-25 使用 `gpt-5.6-terra` / `high` 完成只读 Main、持久 Workflow Orchestrator、`AutonomyCycle/DecisionEpisode` 与 DecisionJournal 基础投影，独立 `gpt-5.6-sol` / `high` 多轮并发与故障验收最终无 P0–P3。用户、时间表、市场/数据事件触发具备规范 hash 与持久幂等；typed plan/task、租约 fencing、预算、超时、取消及实际 artifact fan-in 可跨进程恢复。并发首次精确写入仅产生一套 task，非精确重试拒绝；DecisionJournal 从 episode 绑定的追加式源事件增量重建并保留 DECISION_TIME/POST_HOC。实现 commit 为 `8be2e36`；`make check` 通过（contract `215 passed`、property `9 passed`、mypy `48` source files），真实 PostgreSQL 全量为 `266 passed`，8 项迁移往返通过。没有 LLM 调用或交易副作用。

## 最近完成：V1-009

2026-08-25 初始使用 `gpt-5.6-terra` / `medium` 实现研究版 Pre-trade Critic，因独立复核发现安全关键持久化与权限边界而升级至 `gpt-5.6-terra` / `high` 加固；独立 `gpt-5.6-sol` / `high` 最终复验无 P0–P3。实现 commit 为 `efd832a`。Catalog 1.4、不可变 Critique、固定 policy/revision、Research 三产物实际 fan-in、专用 fenced PostgreSQL completion、持久 hydration、ACL 和 migration downgrade 边界均已完成。V1-010 尚未提供权威诊断，因此八类检查固定为 GAP/UNRESOLVED、DATA_LEAKAGE 为 HIGH，结论只能 DEFER，迭代上限为 1；调用方不能注入诊断或 verdict。`make check` 通过（contract `224 passed`、property `9 passed`、mypy `50` source files），全新 PostgreSQL 全量 `276 passed`，8 项 migration round-trip 与 populated downgrade 原子拒绝通过。没有模型调用、诊断工具、StrategyCandidate、TradePlan 或交易副作用。

## 最近完成：V1-010

2026-08-27 使用 `gpt-5.6-terra` / `high` 实现，独立 `gpt-5.6-sol` / `high` 六轮对抗复验最终无 P0–P3；实现 commit `67faddf`。新增精确版本的 market/historical/feature/contract、memory/experiment、L0/L1、walk-forward、成本/滑点 stress 与 counterfactual 工具，以及独立 Diagnostic Producer 和 Catalog 1.5 Critic worker。冻结 request/config/split/cost/stop/scope 可跨 JSON/进程完整重放；结果与上游 feature/memory/experiment 由 composition-root trusted ports 验证，真实 V1-005 `FeatureObservation` 谱系、PIT/有效期、失败实验、工具 metrics 及八类 diagnostics 皆 fail closed。冻结 `MarketSnapshot → 11 tool results → 8 diagnostics → Critic → AgentTaskEnvelope/StructuredArtifact` 垂直链可重放，缺失/重复/过期/篡改诊断只产生可审计 FAILED，不产生 PASS artifact。`make check` 通过（contract `232 passed`、property `9 passed`、mypy `53` source files）；全新 PostgreSQL 升级到 head 后全量 `284 passed`，8 项 migration round-trip 通过。未实现真实模型调用、V1-011/V2、StrategyCandidate、TradePlan、Order/Fill/Position 或任何交易副作用；完成只触发 `MVP-R-001`，不等于 MVP 已成立。

## 历史 Gate：MVP-R-001

立即按 [`MVP-RESEARCH-VALIDATION.md`](./MVP-RESEARCH-VALIDATION.md) 启动研究可用性试验：补齐最小真实模型调用、受限串行工具循环、少量授权真实 PIT 数据和 Replay/Evaluation Harness；先跑 30 个诊断 Episode 并冻结评分，再跑至少 50 个新封存 holdout Episode，最后完成至少 10 次真实用户 shadow 研究。

只有硬安全、智能有效性和用户价值三类门槛全部通过并由用户/产品治理记录 `GO`，才能称为 MVP-R 并启动 `V1-011`。`ITERATE/REPAIR` 只允许在预注册预算内修正和复验；`STOP/PIVOT` 时不得因已有投入自动继续 V1/V2。

## 固定工作流程

本节的“授权/审批”指开发任务、代码合并、数据发布和治理 Activation 权限，不是产品运行中的逐笔模拟交易批准。

1. 先读本文件、`ROADMAP.md` 和任务引用的 PRD/技术章节。
2. 确认任务已获用户授权，且不会扩大到真实交易或外部启用。
3. 在新项目仓库记录 HEAD、工作区、负责人和开始日期；不得把旧仓库状态当成阻塞条件。
4. 先写 Acceptance 对应的测试或检查，再实现最小任务范围。
5. 使用新项目隔离配置、临时数据库和合成/获授权数据；不得读取旧业务数据库作为默认依赖。
6. 运行任务测试、相关集成测试和当时可用的全量回归。
7. 只有 Evidence 可复核时才更新勾选；同时更新本文件的阶段、最近完成、下一任务、风险和验证结果。
8. donor 复用必须单独通过 `LEGACY-ASSET-REUSE.md` 的资格门禁；复制代码不等于功能完成。
9. 合并、发布数据、策略晋升和运行启用分别审批。

## 进度更新模板

```text
Current version:
Current task:
Status: NOT_STARTED | IN_PROGRESS | BLOCKED | COMPLETED
Owner:
Workspace/branch:
Started at:
Completed at:
Acceptance checked:
Evidence:
New risks/open decisions:
Next task:
```

## 新对话可直接使用的提示

> 请先阅读 `/Users/qiu/work/futures-agent-os/docs/HANDOFF.md`、`ROADMAP.md`、仓库根 `README.md` 及当前任务引用的 PRD/技术章节。这是完全独立的绿地项目；`/Users/qiu/futures_workflow` 仅是 donor，不继承其运行状态，也不把其能力计作新项目进度。`MVP-R-001/002` 已停止，`MVP-R-003` v1 记为测量方案失败，其 Evidence 不得覆盖或改写成通过。`MVP-R-004` 已确认 `STOP/PIVOT`。`MVP-R-005` Research Decision Brief 已通过 correction-v5 独立功能复核并完成，但不是 `GO` 或独立真实用户验证。当前无开发任务获授权；正式 MVP-R eval 与治理 `GO` 前禁止 30/50/shadow、禁止启动 `V1-011`。保持研究与模拟边界，并记录实际执行器/model/effort、测试和 Evidence。
