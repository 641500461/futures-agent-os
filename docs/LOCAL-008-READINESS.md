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

即使 grant 文件有效，readiness 也不会替代完整规则、日期化交易日历、Q3/Q4 数据清单或 owner 风控。任何字段缺失、过期、重复覆盖或类型不正确都会返回 `READINESS_FAIL_CLOSED`；命令返回码为 `1`，且不写入行情、不创建订单、不改变交易权限。
