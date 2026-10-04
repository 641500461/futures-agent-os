# futures-agent-os

一个完全独立的期货智能研究与模拟交易绿地项目。系统目标是让受约束的 Agent 自主发现机会、研究、模拟交易、盯盘与复盘；交易真值和风险许可始终由确定性内核掌握。

当前阶段：本地研究与模拟交易系统；V0–V5 Exit 均已通过，MVP Closure 为 `MVP_ACCEPTED`。本地合成模拟和复盘可以立即运行，真实行情驱动模拟按品种经过授权、规则、日历和 Q3/Q4 质量门禁后启用。Grok Bot 已通过 operator 接口接入固定模拟账户，并完成真实 `NO_TRADE` 判断；生产账户尚无开平仓成交及其复盘，动态每日限价仍待部署和现场验收。进度以 [`Roadmap`](docs/ROADMAP.md) 与 [`实施文档`](docs/GROK-BOT-INTEGRATION-PLAN.md) 为准。Paper/L5 和真实交易不在系统范围内。

## 本地开始

要求：Python 3.14、[uv](https://docs.astral.sh/uv/)。

```bash
uv sync --locked
uv run futures-agent-os health
uv run futures-agent-os trial --instrument SHFE_RB_2701 --at 2026-09-14T01:00:00Z
uv run futures-agent-os research --limit 1
uv run pytest
```

也可以运行：

```bash
make check
```

`trial` 会在内存中运行一次完整的研究到模拟交易周期，输出确定性成交、保护、结算、复盘和 Decision Journal 结果。它不连接交易所、不发送真实订单，也不需要外部凭据；省略 `--at` 时使用当前 UTC 时间，传入固定时间可重复结果。

要验证系统已经可用，直接执行：

```bash
uv run futures-agent-os trial --instrument SHFE_RB_2701 --at 2026-09-20T12:00:00Z
```

成功时会返回 `LOCAL_TRIAL_COMPLETED`、`SIMULATED_EXECUTION`、`POST_TRADE_REVIEW` 和 9 条去重 Journal 记录。该命令用于验证 Agent 提案到 owner 风控、模拟成交和复盘的本地链路；它本身使用确定性合成行情，不代表真实行情驱动 Agent 已放行。

`--instrument` 可切换到 `SHFE_RB_2701`、`DCE_I_2701` 或 `CZCE_MA_610` 等显式本地模拟合约；这条入口使用确定性合成行情，真实 TqSdk 行情仍由 `market-data readiness` 和 `market-data capture` 门禁管理。

在已配置本机 grant、规则和日期化日历后，可用一条命令完成真实行情采集到本地模拟复盘。以下示例使用夜盘至 02:30 的沪银和沪金：

```bash
uv run python scripts/run_live_tq_simulation.py \
  --symbols KQ.m@SHFE.ag KQ.m@SHFE.au \
  --credentials-file .runtime/tqsdk.toml \
  --grant-file .runtime/tqsdk-grant.json \
  --rule-file .runtime/tqsdk-rules-precious-metals.json \
  --calendar-file .runtime/tqsdk-calendar-precious-metals.json \
  --root .runtime/tq-data
```

该命令依次执行真实行情 Q2/Q4 留存、MarketSnapshot 组装、Agent 提案、owner 风控、本地模拟成交、保护退出、结算和复盘；输出始终为 `execution_authority=false`。这是一次性组件集成演示：每次运行新建账户，退出行情条由脚本根据同次报价及涨跌停构造，交易与复盘部分保存在内存。演示成交和盈亏不能作为连续模拟业绩或 Grok Bot 已接入的证据。

`research` 默认生成绑定当前 manifest 的研究运行计划；增加 `--execute` 才调用配置的研究模型。该入口不产生 Order、Fill、Position 或账本副作用。

飞书长连接以 `uv run futures-agent-os gateway run` 启动。正式入口会处理“状态”“运行模拟”“复盘”三个有界文本命令，并将最近一次合成模拟 artifact 保存在 `.runtime/operator/` 供重启后复盘；暂停、撤销和 Kill Switch 不能通过自由文本触发，只能使用系统预签发的一次性控制卡片。

启动前可用 `uv run futures-agent-os gateway doctor --config /absolute/path/to/local-config.toml` 做只读检查。它会核对 PostgreSQL 可达性、migration head、Feishu 身份映射和 inbound/outbox 队列；transport 连通性仍需看网关运行日志或已有连接确认，不会被配置存在误报为在线。长期运行可使用 `scripts/run_local_gateway.py --config ... --state-dir ...`，它提供单实例锁、信号收尾和稳定错误码，适合交给本机进程托管器。

质量门禁的本地命令与 CI 完全相同：`make lock format lint type scan schema`，以及
`make test-unit`、`make test-property`、`make test-contract`。真实 PostgreSQL 验收使用
隔离数据库，例如：

```bash
FAO_DATABASE_URL='postgresql+psycopg://<local-user>@/futures_agent_os?host=/tmp' make test-integration
```

CI 使用无密码的临时 PostgreSQL `trust` 服务；本地连接串必须指向 disposable database。

健康检查只验证新项目自身，不读取 `/Users/qiu/futures_workflow` 的代码、配置或数据库。

## 仓库结构

- `apps/`：未来独立运行进程的入口边界。
- `src/futures_agent_os/`：按领域上下文组织的模块化单体。
- `schemas/`：Artifact、Tool、Event 与 API 契约。
- `migrations/`：新项目 PostgreSQL schema migration。
- `tests/`：单元、契约、集成、回放、故障与 Agent eval。
- `datasets/`：合成数据与 manifest，不承接旧系统运行状态。
- `docs/`：PRD、技术方案、架构、ADR、上下文地图、Roadmap 与交接记录。

开发进度只以 [`docs/ROADMAP.md`](docs/ROADMAP.md) 为准，跨任务交接先阅读 [`docs/HANDOFF.md`](docs/HANDOFF.md)。
开发任务的模型选择与升级规则见 [`docs/DEVELOPMENT-MODEL-POLICY.md`](docs/DEVELOPMENT-MODEL-POLICY.md)。
产品运行时 V1–V5 的 LLM workload、模型 Profile 与升级规则见 [`docs/LLM-SCENARIO-AND-MODEL-ROUTING.md`](docs/LLM-SCENARIO-AND-MODEL-ROUTING.md)。

## 产品边界

- 仅用于研究与模拟交易，不接入真实资金或真实下单。
- 默认是个人自用、单用户、可信本机部署；对抗性本地防篡改、多租户和零信任安全加固不作为默认开发目标，具体边界见 [`docs/SECURITY-THREAT-MODEL.md`](docs/SECURITY-THREAT-MODEL.md)。
- 旧 `futures_workflow` 仅是 donor，不得成为运行时依赖。
- Agent 不得直接创建 Order、Fill、Position 或 LedgerEntry。
- 风控、执行、账本、保护与恢复必须可在没有 LLM 的情况下确定性运行。

## 许可证

MIT，见 [LICENSE](LICENSE)。
