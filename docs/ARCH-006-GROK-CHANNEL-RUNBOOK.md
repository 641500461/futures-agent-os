# ARCH-006 专属 Grok Bot 隔离通道

本阶段接通项目专属 **futures-agent-os** Bot，平台 ID `8315d4a6-5a65-4035-9b0b-80bde801988f`。其他 Bot 的连接诊断不算本项目送达证据。两个既有研究/交易例程保持用户原先的暂停状态，旧 proposal route、生产服务、账户、授权与真实路由不变；生产者切换属于 ARCH-007。本入口只接受 `fao_arch006_*` 隔离数据库。

产品 Main 仍为 GPT-6.1 Sol/low。本通道没有新增模型调用，不接 LLM、真实路由或交易授权 writer；开发和独立复核按用户指派 GPT-6.1 Sol/medium，提供方未暴露的实际身份/effort 字段明确 NOT_EXPOSED。

## 实际接线

`channel_gateway/grok_sources.py` 独立扫描已提交的来源：ARCH-002 的 `agent_shadow.summary_outbox` 与真实 workflow trigger；ARCH-004 的完整 requested/resolved/rejected、订单、成交、账本和全部实际持仓关联风险请求（含收紧 stop、拒绝及 stale）；ARCH-005 的复盘、Reflection、冻结实验及治理结果；本通道发出的既有 operator pause/resume 的最终结果。来源都保留 source_ref、hash、证据范围与 owner trading_date。没有交易日来源时明确 UNKNOWN，绝不按自然日期猜测。

ARCH-002 与学习冻结中的原生 account/decision_scope 精确过滤。ARCH-004 原始记录没有 decision_scope，本阶段以操作者显式指定的 account + strategy_refs → decision_scope 配置映射作为范围依据，不能声称原始计划已经记录该 scope。该映射是可信本机 owner 配置，不从 Bot 文本推断；扩展范围需另行提供明确绑定。旧非 UUID shadow account 可只读查询，不强制 UUID cast，也不能控制一个不匹配的 canonical 账户。

投影使用现有 `SupervisionCard`、`PostgresGatewayStore.enqueue_notification` 和 `fao.outbox`，与业务 owner 没有同步回调。每轮按类型读取最多 1000 个**尚未投影**的来源；排除已投影项后继续推进，不因旧项耗尽第一页而饥饿。精确 why 在 SQL 限制前按 source_ref 过滤，不依赖第一页。例行 NO_TRADE 不逐条投影，在账户/scope/交易日报告中聚合；sync 的 SQL 直接排除这些例行项，不能挡住后续重要消息。

入站消息复用现有 `fao.inbox`、`fao.agent_task`、`task_lease`、身份映射和租约 fencing。`GrokInboundWorker` 仅领取本 binding 的 Grok 任务，锁定有效 task/lease，在**同一事务**完成 handler、既有 OperatorPort 排队、冻结回复 outbox 与 task completion；任一异常可回滚并跨重启重试，没有“副作用已提交但回复重新计算冲突”的窗口。过期/旧 token 不能完成任务；协议错误也生成有 scope 的可投递 REJECTED，不宣称业务系统停止。

## 精确送达层级

| 层级 | 实际证据 |
|---|---|
| RECORDED | 本地 durable outbox 已提交，尚无 Bot 读取证据 |
| ATTEMPTED | 正确 Bot/scope 的 CLI 领取，记录 attempt 和租约 |
| SENT | Bot 确认读取具体精简通知清单及关联 source hash；核对 outbox ID、attempt、worker、内容 hash、当前未过期租约、binding，持久 `grok_channel_receipt` |
| PROVIDER_ACK | 本接口没有此提供方回执，始终不推断 |
| USER_READ | 没有真实已读回执，始终不推断 |

通用 outbox 的 `DELIVERED` 仅为本地 adapter 状态。本 Grok 查询只在实际 `grok_channel_receipt` 存在时报告 SENT，不把一般 DELIVERED 或写入 summary/outbox 当成送达。

默认 pull 返回精简清单，保证确认元数据不会被整个原始事实包挤出工具输出。计划摘要含原拟/最终数量、入场、绝对 stop、金额风险、owner 理由、来源/交易日。完整来源仍由 exact why 查询。`confirmation_scope=COMPACT_NOTIFICATION_MANIFEST_AND_LINKED_SOURCE_HASH` 明确 Bot 确认的是这份通知清单，不声称它已阅读整个数据库或所有上游 artifact。

每轮按 CRITICAL → RISK → ACTION_REQUIRED → TRADE → INFO、创建时间领取。精确 ACK 重试只有一份 receipt；内容/账户/scope/Bot/会话不匹配、过期 attempt、同 worker 重启后的旧 attempt 均拒绝。`pull --resume` 只重读当前 worker 的未过期领取，不增加 attempt、不清租约、不延长截止；过期后正常 pull 获取新 attempt。确认后不重复领取。

## CLI 与独立 worker

先为**新的隔离库**迁移到 `0032_arch_006_grok_delivery`。真实 Bot 渠道验收绑定如下；这些是本地合成模拟事实，不是生产业绩：

```sh
cd /Users/qiu/work/futures-agent-os
.venv/bin/python -m futures_agent_os.channel_gateway.grok_cli \
  --database-url 'postgresql+psycopg://qiu@/fao_arch006_shadow_20261030_impl?host=/tmp' \
  --account 01a18ab1-e347-7072-86cd-c58f36f1fb22 \
  --scope arch006-channel-acceptance --strategy strategy:test \
  --conversation futures-agent-os --bot-id 8315d4a6-5a65-4035-9b0b-80bde801988f register
```

使用同一前缀运行：

```text
sync
pull --worker grok-fao-acceptance --limit 1 --lease-seconds 300
pull --worker grok-fao-acceptance --limit 10 --resume
ack --outbox-id <id> --attempt-number <n> --worker grok-fao-acceptance --content-sha256 <hash> --receipt-ref grok-bot-read:<confirmation-id>
status
why --source-ref arch-intent:arch006-channel-canonical-seed
why --source-ref arch-intent:arch006-channel-canonical-seed --full
report --trading-date 2026-10-30
monitor
```

`why` 默认精简；`--full` 给完整 owner 来源。长输出可重定向到本机文件后有界读取，不上传完整事实。`monitor` 复用现有 NotificationSLOPolicy/监督表记录超时升级，不改变 delivery_level，不暂停服务或扩大交易授权。只有 Bot 实际执行读取/确认才能提升到 SENT；独立本地 worker 不会替 Bot ACK。

提供独立的有界 worker 入口：

```sh
.venv/bin/python scripts/run_arch_grok_channel.py \
  --database-url 'postgresql+psycopg://qiu@/fao_arch006_shadow_20261030_impl?host=/tmp' \
  --account 01a18ab1-e347-7072-86cd-c58f36f1fb22 \
  --scope arch006-channel-acceptance --strategy strategy:test --steps 1
```

`--steps N` 或明确选择的 `--forever --poll-seconds 5` 只扫描来源、处理入箱与监督通知。该进程不调用模型/成交/实验，不安装 launchd、Bot timer 或任何自动化，也不自动处理 owner 控制命令。通知处理异常只在自身进程记 RETRY；owner、保护、账本和学习先独立提交，断线不反向阻塞。源码与入口可运行不等于生产已经安装或无人值守轮询已启用。

## 用户消息、why 与报告

真实用户消息使用稳定 event ID 和该消息带时区的 occurred_at，重试保持 ID/内容/时间完全相同。动作 WHY、REPORT、PAUSE、RESUME、STATUS、QUESTION 是封闭协议，不能从自由聊天推断任意业务副作用。示例同前缀：

```text
inbox --event-id grok-arch006-why-1 --occurred-at <actual-message-ISO-time> --kind WHY --input -
```

输入 `{"source_ref":"arch-intent:arch006-channel-canonical-seed","text":"为什么原拟四手最终一手？结构止损是否改变？"}`，再执行 `process` 和 pull/ack 回复。不存在或超出绑定的引用返回 NOT_FOUND，不找另一账户或最新一条来代答。开放式问题若直接提交此入箱协议，处理器只保存原文并返回 DEFER，需明确来源或交易日后才生成确定性事实答复。这是入箱处理器的协议边界，不限制 Bot 自然对话：Bot 可用已安装总览、why 或报告查证后解释，也可诚实说明未知；不能冒充一次新增 Main 推理或执行业务操作。

REPORT 输入 `{"trading_date":"YYYY-MM-DD","text":"…"}`。报告在 SQL limit **之前**按 owner trading_date 过滤；NO_TRADE 总数精确全量计数，展示来源每类最多 1000，显式披露 `details_may_be_truncated` 和 `displayed_no_trade_count`，不把有限明细计数冒充完整总数。未知交易日来源排除并声明，夜盘不按自然日重分。

## 暂停/恢复

仅用户明确要求时入箱 PAUSE/RESUME，payload 为 `{"user_authorized":true,"text":"用户原话与明确隔离范围"}`。handler 核对当前 canonical 账户，调用既有 `OperatorPort.submit`，只返回 INTENT_RECORDED 和 operator_task 引用。它没有直接修改账户/资金/订单/保护。旧 `OperatorProcessor` 仍是控制执行 owner，stop fence 原样阻断 resume；失败不会改成成功回复。

隔离验收可由操作者执行同前缀 `owner-step`，它首先拒绝任何不属于该 binding 的 pending 命令或非 pause/resume，再调用现有 `OperatorProcessor.process_pending`。这是显式隔离测试 step，不是 Bot 例程或生产部署；Skill 禁止 Bot 自行执行。完成后 `sync` 投影实际 COMPLETED/FAILED `operator-result`，再由正确 Bot pull/ack。暂停后已有硬保护仍继续。不得为通过验收清生产 fence、恢复账户、重启服务或新增提案。

## 验证范围

机制测试使用单独的 `fao_arch006_shadow_20261030_tests`，**不要对真实渠道源库 impl 执行清理测试**：

```sh
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch006_shadow_20261030_tests?host=/tmp' \
  .venv/bin/pytest tests/integration/test_arch_006_grok_channel_postgresql.py
```

11 项测试涵盖实际004 owner订单/成交/账本→通知、005独立worker离线学习、精确SENT、priority/lease/跨Bot与scope、入箱幂等和owner控制门禁、缺来源、并发领取、1001条NO_TRADE不挡重要通知、逐批投影推进与exactwhy、交易日先过滤与legacy账号、精简重读不延租、错误可投递及通知写入失败仍由独立硬保护提交退出。合成 Main summary 和预计算实验 fixture 明确标注，不冒充真实模型或新执行的研究工具。独立复核、真实专属 Bot 对话/SQL receipt 读回与全局检查另记 Evidence；只有对应证据齐备才由 ROADMAP/HANDOFF 收尾。

真实渠道验收发现完整原始事实造成工具截断，现已改默认 compact manifest 并使用 fenced resume 修复，不通过手工清租约绕过。人工对话与实际 Bot 读回是传输证据；合成模拟财务和历史研究仍是隔离来源，不因此成为真实市场或生产激活证据。pull-only 的展示延迟取决于 Bot 下一次主动运行，断线期间不保证聊天实时通知，不宣称提供方 ACK/用户已读。


## 当前双品种反馈入口（ARCH-008，2026-11-12）

当前 `scripts/arch007_installed_channel.py overview` 单独绑定 `.runtime/maint004/installed.json` 与现有双品种模拟库，只读生猪 DCE.LH2701、铁矿石 DCE.I2701 / main-lh-i-simulation。精确验证 account/scope/strategy/config/producer/generation，单事务 REPEATABLE READ READ ONLY；读取失败原样报错，不能回退旧白银数据。先读取前置 `operator_summary`；其他有界来源明细保留原时间及引用。其他非 overview 动作保持旧白银渠道绑定，不可用于双品种问答、控制或回执。

逐合约按角色最近一次真实 provider 调用分别说明失败、恢复或成功分析；DEFER、NO_TRADE、来源短路与缺完整计划不是模型调用失败。最新短路流程不覆盖最近真实 Main 判断；旧成功也不构成当前执行许可。只读 SQL 只能列出历史持久事件与最近分析所用报价，不能凭全局心跳断言两合约实时新鲜，也不能凭旧/空记录断言 RAM 行情停止。

“研究资料”必须落实为具体任务：即时 Main 输入的观察窗口与旧六轮复盘触发的冻结实验分开。冻结实验研究连续两次、每60秒同向盘口量差≥20%相对单次规则的扣费表现，现有 NEED_MORE_DATA 只是资料充分性检查，完整机会/退出路径、冻结后样本和已注册日内回放器仍缺；没有执行证据时不得声称后台正在补资料或回测。新增有界 RAM 分钟抽样输入也不满足该冻结实验的观察时钟、完整样本或可执行退出路径要求。长期停滞时说明具体缺口与有依据的下一步，不只重复“还在等”。

盈亏取精确账户与合约账本，REALIZED_PNL 加有符号 FEE 为净已实现。此次核对的旧三轮生猪净亏745.008元、铁矿石净亏590.905元；原 Main 按合约表述正确，Bot 先前的金额归属疑问已由原输出与账本核实，不继续描述为待核实。保留原历史消息，不改写真实研究记录或冒称新 Main 成交。

## 已安装 Bot 的对话职责（ARCH-008 A10，2026-11-09历史记录）

原设计的[消息场景](SYSTEM-ARCHITECTURE-RESTORATION-PLAN.md)要求重大事件、研究结论与每日摘要可解释地到达用户。Bot 是主要的用户对话与沟通协调入口，应根据问题和有依据的变化决定讲什么；总览工具提供事实，并不把对话限定为固定的六栏状态表。内部 Main 负责研究判断，确定性领域服务负责账户、风险、订单、成交与账本事实；沟通职责不改变任何业务权限。

具体措辞与主动沟通规则见[已安装渠道 skill](../skills/futures-agent-os-installed-channel/SKILL.md)。通常用两到四个自然中文短句，优先讲事件、影响和下一步，确需用户授权或选择时才提问。重大事件、失败、重要研究变化及长时间未解释的停滞值得主动说明；重复暂缓可以合并。只有发送安排已经实际配置并验证，才谈按时汇总，不承诺尚不存在的节奏。默认不向用户展示代次、哈希、内部编号、技术状态码或代码；精确来源和回执仍在内部保留，技术追问时按需提供。

没有进展须区分市场不确定、研究资料缺口与工程失败；收盘前尚无当天完整日线不自动构成数据故障。解释须区分分析、待检查计划、已提交订单与真实模拟成交；历史交易不能冒称新增。此处仅更新对话格式与来源使用政策，不新增模型提示、不改变运行服务，也不实现或证明自动聊天传输。单次状态答复不代表旧通知已经逐项读取，更不代表用户已读。


### 同一现场事实的自然表达示例

以下根据2026年11月9日14:50的实际 Bot 查询整理，仅示范表达，不是新一次查询或已发送消息，也不要求每次照抄这些栏目。

用户问“现在怎么样”：

> 14:50查到，行情在正常更新，目前空仓，今天没有新增模拟成交。最近完成的分析还没形成可提交交易检查的完整计划，所以没有下单，也没有挂单。午后的模型调用曾失败过，但之后已有分析完成；还不能把已有的历史回测结果当成当前可以交易的依据。

用户追问“是不是数据有问题，为什么一直没进展”：

> 最近的分析仍没确认当前是否值得交易，也缺少完整的进出场和保护方案。模型还提到了今天的完整日线未出现，但现在尚未收盘，这本身不能说明行情坏了；需要核对的是研究实际要用哪个时间窗口，不能据此保证何时能形成交易计划。

用户问“以后会自动告诉我吗”：

> 自动通知还没有接通和验证，目前不能承诺定时发送。这次查到并回复了状态，不代表之前积压的通知已经逐条处理。
