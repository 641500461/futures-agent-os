# LOCAL-008 readiness 诊断

`market-data readiness` 是只读门禁诊断，不是交易启动命令。它会读取当前实际合约的来源元数据，构建短期 PIT `InstrumentRegistry`，然后逐品种报告：

- `identity_ready`：主连是否绑定到同品种实际合约；
- `source_use_grant_present` / `source_use_grant_effective`：是否存在逐品种、逐时点的 TqSdk 用途记录；
- `simulation_use_granted`：是否同时包含模拟决策和模拟执行用途；
- `rules_eligible`：是否已有完整 `ContractRuleRegistry` 所需的八类规则事实；
- `decision_eligible`：以上门禁是否全部通过；
- `execution_authority`：本项目真实订单权限，永久为 `false`。

默认诊断 SHFE.RB、DCE.I、CZCE.MA：

```bash
uv run futures-agent-os market-data readiness \
  --credentials-file .runtime/tqsdk.toml \
  --timeout-seconds 30 \
  --max-age-seconds 3600
```

如果操作者已经从供应商条款中取得逐品种、逐用途的书面依据，可通过 `--grant-file` 提供本机 JSON。该文件只记录条款证据引用和用途，不放 TqSdk 用户名或密码：

```json
{
  "grants": [
    {
      "source_ref": "tqsdk:quote:v1",
      "varieties": ["SHFE.RB", "DCE.I", "CZCE.MA"],
      "allowed_uses": [
        "SIMULATION_DECISION",
        "SIMULATION_EXECUTION",
        "LOCAL_RAW_RETENTION"
      ],
      "evidence_ref": "evidence://operator/provider-terms/version-1",
      "evidence_sha256": "<64 lowercase hex characters>",
      "recorded_at": "2026-09-18T00:00:00Z",
      "effective_until": "2026-12-31T00:00:00Z",
      "redistribution_allowed": false,
      "environment": "LOCAL_ONLY"
    }
  ]
}
```

当完整规则和日期化日历证据也已经审核并落盘时，必须成对传入：

```bash
uv run futures-agent-os market-data readiness \
  --credentials-file .runtime/tqsdk.toml \
  --grant-file .runtime/tqsdk-grant.json \
  --rule-file .runtime/tqsdk-rules.json \
  --calendar-file .runtime/tqsdk-calendar.json
```

`--rule-file` 与 `--calendar-file` 不能只传一个；命令会把每个实际合约的来源时点转换为上海交易所时钟，并要求三方权威在同一 `as_of` 下成功解析。

即使 grant 文件有效，readiness 也不会替代完整规则、日期化交易日历、Q3/Q4 数据清单或 owner 风控。任何字段缺失、过期、重复覆盖或类型不正确都会返回 `READINESS_FAIL_CLOSED`；命令返回码为 `1`，且不写入行情、不创建订单、不改变交易权限。

在连接行情前，可以离线检查 grant 是否覆盖三品种、三项采集用途和指定时点：

```bash
uv run futures-agent-os market-data grant-check \
  --grant-file .runtime/tqsdk-grant.json \
  --at 2026-09-18T07:00:00Z
```

该命令不读取凭据、不连接 TqSdk、不写行情；它只输出 `TQSDK_GRANT_READY_OFFLINE` 或 `TQSDK_GRANT_FAIL_CLOSED`。通过离线检查仍不代表完整规则、交易日历或 Q3/Q4 已就绪。

完整规则证据进入代码前，使用 `load_tq_contract_rule_registry` 读取 `tqsdk-contract-rule-release-v1` JSON。每条规则必须绑定现有 `InstrumentRegistry` 的实际合约，并同时提供乘数/物理单位、tick/报价单位、最小报单量、初始与维持保证金、开仓/平仓/平今手续费、涨跌停、交易时段、最后交易日、交割限制、持仓与日内开平限量、offset 规则。该装载器拒绝缺字段、二进制浮点、单位错配、未来不可见 provenance、重复实际合约和跨合约规则；它只发布 `ContractRuleRegistry`，不会自动创建 grant，也不会推导 TradingCalendar。

交易日历证据使用 `load_tq_trading_calendar` 读取 `tqsdk-trading-calendar-release-v1` JSON。每个 schedule 必须写明 exact variety、trading date、每个 session 的 phase 起止时间、事件时间、revision 和 provenance；闭市与跨 owner 的引用事件也必须显式列出。装载器不使用星期推导或自然日回退，未列出的日期由 `TradingDateService` 返回稳定 Failure。规则与日历都通过后，再交给 `check_tq_reference_release` 做同一实际合约和同一 `as_of` 的最终绑定。

## 受授权的行情窗口采集

`market-data capture` 只在明确授予“模拟决策 + 模拟执行 + 本机原始留存”三项用途时连接 TqSdk。它不是 readiness 的绕过路径：主连仍会解析到当前实际合约，完整规则仍必须提供，且缺少 grant 时在构造 TqSdk 会话前直接返回失败。

规则和 grant 已经由操作者审核后，可按显式品种采集短窗口：

```bash
uv run futures-agent-os market-data capture \
  --symbols KQ.m@SHFE.rb KQ.m@DCE.i KQ.m@CZCE.MA \
  --credentials-file .runtime/tqsdk.toml \
  --grant-file .runtime/tqsdk-grant.json \
  --rule-file .runtime/tqsdk-rules.json \
  --root .runtime/tq-data \
  --duration-seconds 30 \
  --min-samples 3
```

采集器会先校验用途授权，再固定实际合约、检查源时间单调性和盘口一致性，最后写入不可变 RAW/NORMALIZED_PIT Q2 对象并执行 Q4 quote-window 认证。输出中的 `decision_eligible` 和 `execution_authority` 仍为 `false`：Q4 quote window 还必须与同一 `as_of` 的日期化 TradingCalendar、Instrument/Rule resolution 组装成 `MarketSnapshot`，才能进入 Agent → owner 风控 → 本地模拟成交链。该命令永远不调用下单接口，也不表示 Paper 或真实交易已启用。
