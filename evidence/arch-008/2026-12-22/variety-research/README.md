# ARCH-008 分品种期货 K 线研究

面向当前项目十个品种的本机历史试验。输入为已完成的多周期 K 线，输出为确定性方向、拟合记录、历史现金变动和校验结果。没有模型调用或订单端口。未改变在用模拟服务、账户、数据授权、开仓规则或休眠设置。

[逐品种结论](report.md) · [成本与曲线](report.html) · [信号与成交](opportunities.md) · [共用趋势对照和风险预算](audit.md) · [全部候选](comparisons.csv) · [逐笔现金流](trades.csv) · [工作区及分支清点](workspace.md)

## 如何读结果

- 先看 [主方案](METHOD.md) 中的先后顺序与稳定性要求。每品种开发期比较 31 至 35 条规则，筛选期只比较各类事前代表，最后一条留到 2025 年初至 2026 年 6 月末。前两阶段未通过时，后续只作诊断。重新看过的 2026 年下半年数据只作额外观察。
- 所有候选共用项目手续费快照。主情景把平今优惠补足到平昨水平，进出各付一跳。另列原费率、每边两跳、费用加压、等待五分钟及联合加压。跨日浮动与最终逐笔损益分别核对。表中以人民币元显示，程序内部以分记账。
- 若两次选择的净额接近，不能仅凭绝对金额比较品种。不同品种的一手名义金额不同。最差窗口、最大回撤、低成交量敏感性、交易次数和单手预算更能说明承受的代价。总净额不能视作收益率或年化收益。
- [共用趋势对照](CONTROL.md)在 2024 年筛选资料读取之前另行固定，10 个品种用同一套规则。原主选择不变。主方案校正 10 项，同时引入共用对照后另列 20 项校正。单手预算检查只测试约束影响。
- [项目状态和验证记录](verification.json)说明测试环境与验收边界。重复计算通过只表明已给定资料、方向和现金假设一致，无法证明未来盈利。独立评审、实际可成交性、业务风控与现场闭环均需后续验收。

## 在干净检出中复算

从仓库根目录使用项目 Python 环境及 NumPy。以下操作只读取仓库中的本地派生资料，不需要期货数据账号、数据库、模型或网络。Node 可用于附加的交互检查。

```sh
R=evidence/arch-008/2026-12-22/variety-research
nice -n 15 .venv/bin/python -B "$R/verify.py"
.venv/bin/python -B -m pytest -o addopts='' -q "$R"
.venv/bin/ruff check "$R"
.venv/bin/ruff format --check "$R"
```

- [screening.py](screening.py) 对照 [protocol.json](protocol.json) 复算四阶段的资格、排序、对照、滚动检验和重采样。各阶段的 `*.freeze.json` 保存选择与时间，`*.metrics.json.gz` 保存各情景与各期指标，`*.derived.json.gz` 包含按日方向、时段可用性、持有区间的现金投影及数据覆盖记录。
- [control.py](control.py) 使用 [control-plan.json](control-plan.json) 和 `*.control.json.gz` 的方向票与补充跨日区间，核对共用对照、额外的 20 项统计下界及预算检查。
- [reconcile.py](reconcile.py) 另行将持有区间拼回完整交易，再与逐日核算比较。结果见 [cash-audit.json](cash-audit.json)。[audit_report.py](audit_report.py) 复核抽样与[负荷记录](resources.json)。[reporting.py](reporting.py) 对照每一项导出结果。[check-report.mjs](check-report.mjs) 检查两个窗口、六种情景、十个品种的切换，以及不同图宽下的读数。
- 离线复算起点是已计算的信号与现金变化。原始 K 线只在当次进程内存中使用。若要重新核对原始信号，必须有有效的历史资料授权和相同口径的供应商数据。历史合约表及数据可能事后修订。不能用模拟行情替代缺失的真实资料。

## 历史采集与分段顺序

以下仅记录产生证据的步骤。已经落盘的冻结结果与当前私有采集目录不应被覆盖。复采应使用相同代码的另一个独立研究副本和有效的[来源范围](historical-use.json)，保留原注册方案与已提交证据，另存新一轮的派生物与时间。登录仅使用本机现有加载器，不在命令行传递认证字段。若出现账户权限或配额拒绝，停止相应采集。

1. [sources.py](sources.py) 用交易日历和历史月份对应表建立上一交易日可知的合约计划。使用成交分钟与已闭合的同月日线，记录合约属性核验。按 1 分钟组成 5、15 分钟，按完整交易周构建周线。
2. [collect.py](collect.py) 分批串行回放，使用同目录 [intervals.py](intervals.py) 投影事前固定的时间区间、止损和费用。开发期先验证可用性与回放，再登记主方案和共用对照。后续按 `fit → check → test → seen` 顺序处理。
3. 每阶段采集结束后先运行 `screening.py freeze 阶段名`，再运行 `control.py prepare 阶段名`。前一阶段选择、代码版本和采集时间不符合要求时，不接受下一阶段结果。不同阶段从空仓开始。
4. [spotcheck.py](spotcheck.py) 只在对应阶段冻结后按预选日期开启另一段窗口，对照完整分钟摘要、5 分钟、15 分钟和交易日原生 K 线。用完整日线按 ISO 周重建上个交易周，另外复算前序日线变化，再用逐分钟标量算法复算止损与成本。[抽样记录](source-recheck.json) 仅保存核对数量和差异，不保存原始价格。
5. 全部完成后运行 `control.py report`、`reconcile.py`、`audit_report.py` 和 `reporting.py` 生成报告。分析代码不写业务表或 Agent 检查点。

## 代码和记录

[signals.py](signals.py) 只接收已完成窗口归纳出的背景和确认量。[pack.py](pack.py) 在方向与后续价格结果之间建立可复算的对应。[replay.py](replay.py) 维护单一头寸、费用、换月与退出状态。[selection.py](selection.py) 负责训练、筛选及时间留出判定。这里的一手研究路径与当前模拟的可下单资格分开。旧版确定性候选及模型评审边界见[原十合约研究](../bar-review/README.md)。
