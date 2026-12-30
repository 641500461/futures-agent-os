# ARCH-002 内部 Main 只读 shadow 运行手册

状态：隔离实现与测试。现场资格、激活、自治 Main 调用和独立复核以 `evidence/arch-002/` 的实际记录为准；此文档本身不表示现场通过。

## 边界与数据

本入口从现有 `fao.grok_simulation_market_event` 与 `market_mark` 读取已消费报价；启用事件监测时还读取 `grok_operator_control`、`grok_simulation_account` 与 `grok_simulation_outage`，SQL 事务设为 `READ ONLY`。所有 workflow checkpoint、Agent 自有快照、Main 原始响应和 `RECORDED` 摘要只写**另一座隔离 PostgreSQL 数据库**的 `agent_checkpoint`、`agent_shadow`。不接订单、成交、账本、账户暂停/恢复、旧 Bot 提案 route 或通知 adapter。`RECORDED` 表示本地 durable outbox，不表示 Bot 或用户收到。

日历输入为操作者认可的日期化 `tqsdk-trading-calendar-release-v1` 文件及其精确 SHA-256。调度只在文件列出的 `CONTINUOUS` phase 内每十分钟创建一个研究事件，忽略 BREAK、closure、未可见与被替代的日历事实；跨午夜仍使用文件中所属的 `trading_date`。现有 `local-simulation:weekday-calendar-assumption-v1` 释放版在 trace 中标 `SIMULATION_CALENDAR_ASSUMPTION`，不推断文件外的新交易日。每次扫描最多 32 个三小时内到期事件；超过五分钟的旧机会持久记 `DEFER`，不补做模型研究。heartbeat 只发现漏事件、恢复租约及发布终态摘要。

`--event-monitoring` 显式启用 MARKET、ACCOUNT、SYSTEM 源事件；同一账户、决策范围、合约和来源类别每十分钟最多进入一个事件。SYSTEM outage 的 `--source-system-symbol` 必须由操作者核对源表后显式指定，例如确约 `SHFE.AG2612` 对应主连 `KQ.m@SHFE.ag`。未指定时只匹配确约及全局 outage。未来才结束的 outage 不可提前进入研究上下文。

`SourceQuoteReader` 保留 source owner 的 snapshot/observation SHA、source ref、事件/可见/处理时点及报价；它不把 sampled bid/ask 当成交 OHLCV、量或持仓量。Main 仅收到这个冻结的只读事实包。ARCH-003 专家尚未接入，因此输出只允许 `NO_TRADE`/`DEFER`；任何 `TRADE`、未知证据引用、无效用量、工具调用、模型或 effort 跳转均转成 `DEFER` 并保存响应。Main 不能创建或路由订单。

## 独立数据库与 profile

先创建专用 shadow DB，并仅在该 DB 执行迁移至 `0028_arch_002_shadow_events`（包含 `0027`）。不要对现有模拟业务数据库执行此迁移。入口要求 source URL 与 shadow URL 的数据库名不同，source 使用只读凭据，并在每次查询事务里再次设 `READ ONLY`。URL 通过参数或环境变量传入，不写入日志或证据。

示例候选 profile 文件；模型按用户选择固定为 `gpt-6.1-sol` / `low`，无 fallback：

```json
{
  "profile_id": "arch002-main-sol",
  "revision": 1,
  "provider": "codex_app_server",
  "model": "gpt-6.1-sol",
  "effort": "low",
  "timeout_seconds": 120,
  "max_tokens": 30000,
  "runner_binary": "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
}
```

资格记录绑定 workload、prompt/schema/空工具集的实际 SHA、runner 二进制 SHA/version、精确模型与 effort、完整 provider receipt。仅在当前显式 session、最近五分钟调度事件与最新三十秒已消费报价同时成立时，可运行真实 Main 资格调用。成功后必须再为确定的账户和 decision scope 激活限时 `SHADOW` binding；无资格或未激活时默认 `DEFER`，无隐式模型。重新绑定同一 profile 也递增 activation version，进行中的旧调用不能冒充新绑定。

```sh
uv run python scripts/run_arch_shadow_service.py qualify \
  --shadow-database-url "$FAO_SHADOW_DATABASE_URL" \
  --source-database-url "$FAO_SOURCE_READONLY_DATABASE_URL" \
  --calendar-file .runtime/tqsdk-calendar-rolling.json \
  --calendar-sha256 "$FAO_CALENDAR_SHA256" \
  --instrument "$FAO_EXACT_CONTRACT" \
  --account-id "$FAO_ACCOUNT_ID" --decision-scope "$FAO_DECISION_SCOPE" \
  --profile-file "$FAO_MAIN_PROFILE_FILE"

uv run python scripts/run_arch_shadow_service.py activate \
  --shadow-database-url "$FAO_SHADOW_DATABASE_URL" \
  --account-id "$FAO_ACCOUNT_ID" --decision-scope "$FAO_DECISION_SCOPE" \
  --profile-file "$FAO_MAIN_PROFILE_FILE" --active-minutes 120

uv run python scripts/run_arch_shadow_service.py run \
  --shadow-database-url "$FAO_SHADOW_DATABASE_URL" \
  --source-database-url "$FAO_SOURCE_READONLY_DATABASE_URL" \
  --calendar-file .runtime/tqsdk-calendar-rolling.json \
  --calendar-sha256 "$FAO_CALENDAR_SHA256" \
  --instrument "$FAO_EXACT_CONTRACT" \
  --account-id "$FAO_ACCOUNT_ID" --decision-scope "$FAO_DECISION_SCOPE" \
  --event-monitoring --source-system-symbol "$FAO_SOURCE_SYSTEM_SYMBOL" \
  --duration-seconds 900 --tick-seconds 5
```

`run` 不需要 Bot 消息。`FAO_SOURCE_SYSTEM_SYMBOL` 由操作者按源数据和确约映射设置；没有已核对映射时省略整个 `--source-system-symbol` 选项。每个 daemon 实例有独立 worker ID；到期租约的 worker 无法写 artifact/outbox 或 checkpoint。模型调用在 DB 锁外，活跃 lease 覆盖 150 秒最大模型超时；崩溃后同一 run 从已提交的 immutable artifact 恢复，只有终态 run 会发布一份摘要。提供方无法承诺断线前后只收到一次请求，因此约束为**一个提交的决策与摘要**，完整原始响应留在 Agent artifact。

## 检查与导出

使用 shadow DB 查询 `agent_checkpoint.v3_autonomy_workflow_run`、`agent_shadow.artifact`、`agent_shadow.summary_outbox`。终态 `OPPORTUNITY_SCAN` 只含 `SNAPSHOT` 与 `OPPORTUNITY_SCAN` 引用；摘要 `delivery_state='RECORDED'`。真实 Main trace 可按 run ID 导出 ARCH-001 冻结的 `SHADOW_DECISION` 结构：

```sh
uv run python scripts/run_arch_shadow_service.py export \
  --shadow-database-url "$FAO_SHADOW_DATABASE_URL" \
  --account-id "$FAO_ACCOUNT_ID" --decision-scope "$FAO_DECISION_SCOPE" \
  --run-id "$FAO_RUN_ID"
```

只有完成 checkpoint 与终态的 run 可导出；崩溃后未完成的 artifact 不会伪装为决策。导出含 `side_effects=[]`、source context artifact 与真实 provider receipt 的引用。先核对实际模型/effort、profile/binding ID、usage、工具/跳转列表和出处，再把它作为现场 Evidence。测试里的注入 transport 仅验证机制，不能作为现场模型调用。
