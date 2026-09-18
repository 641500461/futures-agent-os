# LOCAL-005：TqSdk 多品种只读行情探针

状态：接入基础和 SHFE.rb/DCE.i/CZCE.MA 真实只读连通性已验证，证据见 [`live-probe-2026-09-18.json`](../evidence/local-005/live-probe-2026-09-18.json)。此探针不产生 `MarketObservation` 的决策资格、模拟成交、订单或持仓。

凭据可由本机操作者放进被 Git 忽略的 `.runtime/tqsdk.toml`，权限必须为 `0600`，内容格式如下（自行在本机编辑，勿通过聊天或命令行参数传输真实值）：

```toml
[tqsdk]
account = "你的账号"
password = "你的密码"
```

在终端执行 `chmod 600 .runtime/tqsdk.toml`，确认路径位于**本项目**，不是 donor 仓库。探针不打印账号或密码。

```sh
uv sync --extra market-data --locked
# 二选一：设置 FAO_TQSDK_ACCOUNT / FAO_TQSDK_PASSWORD 环境变量，
# 或使用本项目 .runtime/tqsdk.toml；不要让新系统读取 donor 配置。
uv run --extra market-data futures-agent-os market-data probe \
  --credentials-file .runtime/tqsdk.toml \
  --symbols KQ.m@SHFE.rb KQ.m@DCE.i KQ.m@CZCE.MA
```

输出只包含显式请求的 TqSdk 行情、真实合约、来源时间和取得时间，并固定 `execution_authority=false`。缺凭据、订阅超时、未来或陈旧时间、NaN、盘口缺失、跨品种/交易所主连映射均返回 `FAILED_CLOSED`；不会转用问财或 AKShare。受当前 `InstrumentRegistry` 限制，GFEX 暂不可用。

需要观察一小段连续更新时，使用 `market-data observe`；同一连接内对每个品种按来源时间去重和校验，摘要不含原始报价。最长 300 秒；这里示例为 5 秒：

```sh
uv run --extra market-data futures-agent-os market-data observe \
  --credentials-file .runtime/tqsdk.toml \
  --symbols KQ.m@SHFE.rb KQ.m@DCE.i KQ.m@CZCE.MA \
  --duration-seconds 5 --max-updates 30
```

`SOURCE_UPDATES_PARTIAL` 表示至少一个品种在窗口内没有新的来源时间，不应解释为持续更新；主连换约、逆序、同一来源时间内容冲突或异常盘口会 `FAILED_CLOSED`。该摘要只有来源诊断意义，`decision_eligible=false`、`execution_authority=false`。

要核对现行实际合约的静态元数据候选，可运行：

```sh
uv run --extra market-data futures-agent-os market-data contract-probe \
  --credentials-file .runtime/tqsdk.toml \
  --symbols KQ.m@SHFE.rb KQ.m@DCE.i KQ.m@CZCE.MA
```

交易时段外若仅诊断静态元数据，可显式添加 `--max-age-seconds 3600`；这不表示行情可用于决策。候选核对最小跳动、乘数、涨跌停、限价单量、交割年月、来源持仓/日内开仓限额、到期和来源时段；字段缺失保留为空，不推定为不限量或零限制。仍缺少完整保证金、开/平/平今费用、交易日历、交割限制与完整限额规则，不能据此自动创建完整规则版本。字段含义参考 [TqSdk 官方 Quote 对象文档](https://doc.shinnytech.com/tqsdk/latest/reference/tqsdk.objs.html)。

`market-data identity-probe` 使用同一组参数，可输出当前实际合约及短期主连绑定的 PIT 身份版本摘要；输出明确 `rules_eligible=false`、`decision_eligible=false`、`execution_authority=false`。它不持久化规则、日历或报价，也不是模拟交易的启动命令。

这个探针只验证 read-only source 边界。真实 Agent 模拟决策前，还必须完成来源使用权、品种和合约规则、交易日历、不可变数据清单、PIT/质量等级和完整模拟闭环的独立验收。AG/CU 既有研究 manifest 不因探针支持其他品种而自动扩权；Paper 和真实订单路由仍关闭。

新的 `read_tq_quotes_for_purpose` 是程序内部的用途准入入口，要求另有逐品种、逐用途、带条款证据摘要和有效期的 `TqSourceUseGrant`。本项目目前没有真实 grant；仅能运行上述只读诊断。授权记录本身也不证明供应商已经授予相应权利，必须先核对并保存适用条款证据。即使准入成功，仍须通过完整规则、日历、Q3/Q4 与模拟闭环验收才能开始 Agent 模拟决策。

`store_tq_quote_dataset` 是后续的本机 RAW/NORMALIZED_PIT 留存入口，额外要求明确的原始行情留存权和完整精确合约规则。当前仅有合成测试证明不可变清单与时点关系；没有对真实 TqSdk 报价调用它，产物也只标 Q2，不是 Agent 模拟启动命令。

donor 参考：`futures_workflow` 提交 `4fa37abb7ab6b83f511690ef32391cfab9d52315` 的 `market_data_service.py`、`tqsdk_quote_runner.py`、`futures_universe.json`。新代码是独立重实现，不复制 donor 配置、账号、数据库、订单或 fallback 行为。
