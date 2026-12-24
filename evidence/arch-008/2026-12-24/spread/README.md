# 2021 年以来十品种价差、期限结构与波动收缩

[交互报告](report.html) · [结论与分品种判断](findings.md) · [方法和边界](METHOD.md) · [验证记录](verification.json)

ARCH-008 的本机研究记录。历史截止 2026-12-21，全程用确定性规则。模型没有参与打分或交易，未改变订单、模拟准入或真实资金。每个比较账户的初始权益为 100 万元。所有收益均为历史假设成交扣费后的结果。

## 查一个品种

[聚丙烯](products/DCE.pp.html) · [棉花](products/CZCE.CF.html) · [玉米](products/DCE.c.html) · [燃料油](products/SHFE.fu.html) · [黄金](products/SHFE.au.html) · [沪铜](products/SHFE.cu.html) · [生猪](products/DCE.lh.html) · [铁矿石](products/DCE.i.html) · [豆粕](products/DCE.m.html) · [豆油](products/DCE.y.html)

- 总览按不同预算展示一手可负担比例、实际拦截和成交、成本与盈利集中度。可选历史示例、净额最高、原规则逐年滚动或补充条件逐年滚动。比较多组累计净额时不合计收益。
- 品种页能切换 12 条规则、6 档预算及按年滚动。切换“信号条件”时保留同一编号和预算，显示同一时间段的基础和压力净额变化、保留、移除和新增成交，逐年模式则按各自选法重新计算。示例可直接查看[聚丙烯补充滚动](products/DCE.pp.html?book=walk&confirm=1)和[聚丙烯固定期限规则](products/DCE.pp.html?book=T4-1500&confirm=1)。直接打开生猪页默认看 2023 年起的逐年滚动，其余品种默认看[预设展示方法](diagnostics.json)选出的历史例子。沿曲线滑动查看资金变化，在“逐笔复核”中选择交易，核对进出场、日内极值、分腿成本和当日权益。历史展示顺序不代表推荐。
- [主表](summary.csv)及[十种合约覆盖](coverage.csv)、[全部主力切换](rolls.csv)、[规则](rules.csv)、[判断明细](signals.csv)、[成交](trades.csv)、[年度](annual.csv)、[事前选择](walk.csv)、[各情景](cases.csv)、[连续 252 个交易日](windows.csv)均可离线读取。金额按元显示，计算用分，日期按交易日。
- [去重成交和超限](overlap.csv)、[各档的新增和移除](overlap-shifts.csv)、[0.15% 档基础变化逐条列示](overlap-events.csv)及[超限明细](overlap-loss.csv)识别多条规则遇到的同一成交。
- [六档预算](budgets.csv)、[配对增量](increments.csv)、[新增与被占用的机会](changes.csv)、[超限记录](breaches.csv)、[两腿贡献](legs.csv)、[同进同出风险](leg-risk.csv)与[重抽样](blocks.csv)提供不同角度的复核。
- [上轮 5,640 个候选](medium-tiers.csv)、[上轮账户逐项变化](medium-rules.csv)、[生猪方向与单腿对照](control-summary.csv)、[聚丙烯两档观察的历史检验](pp-robustness.csv)和[增量归因](pp-attribution.csv)均为补充分析。
- 风险和趋势确认另有[逐个候选](confirmation-signals.csv)、[汇总](confirmation-counts.csv)、[六档复算](confirmation.csv)、[原成交拆分](confirmation-pairs.csv)与[各年选择](confirmation-walk.csv)。这些数据是在原结果已知后复算，单独列示。

## 只用当前项目复算

在项目根目录，使用本项目的 Python 环境及本机 Node.js。

```sh
.venv/bin/python -B evidence/arch-008/2026-12-24/spread/verify_spread.py
```

[核对脚本](verify_spread.py)逐步重建历史决策、压力成本、资金轨迹、年度选择、重抽样、补充分析和交互结果，读取本目录和项目内此前的封存派生数据，不读取本机周度目录、账号或网络。压缩文件比较解压后内容。再用独立读表程序与 Node.js 核对页面和逐笔数据，最后跑专项测试。

[主研究数据入口](spread_collect.py)和[生猪核对入口](spread_control_source.py)保留原始采集逻辑。离线复算不运行原始采集。日常复算使用上方命令，主采集入口的取数选项只用于原始采集。生猪对照已存在时重复调用其采集入口，先核对 12 段归档及原始 P2 候选，不再读取行情。归档不完整时核对失败，原文件保持不变。行情来源与使用限制见[范围记录](use.json)。没有把原始 K 线、账户、凭据或服务输出放入档案。派生回放可以复核资金计算，不能代替从有权访问的原生行情重新构建信号。

[逐年选法与信号筛选交叉核算](selection-effects.csv)单列两种改变顺序，按品种、情景、年度查看原选法、新选法和只切换信号的差异。详见[计算说明](METHOD.md)。

## 每周新样本

既有[周度流程](../../2026-12-23/specialized/README.md)随本机原维护任务核对已结束交易周。周六上海时间零点后才可补上截至周五的行情。每次最多补四周，未结束的周不作为零收益。原聚丙烯和玉米从 12 月 24 日计分。燃料油与聚丙烯的双腿重试、共用资金及本次新增的聚丙烯两档比较从 12 月 25 日计分。此前交易日只提供上下文。

- [本机最新周报](../../../../.runtime/arch008-weekly/weekly.md) · [本机状态](../../../../.runtime/arch008-weekly/status.json) · [三条优先策略](../../../../.runtime/arch008-weekly/priority.csv)
- [聚丙烯两档周度数据](../../../../.runtime/arch008-weekly/priority-pp-risk.csv) · [逐信号原因](../../../../.runtime/arch008-weekly/priority-pp-signals.csv)

这些链接指向主工作区的本机数据，不随 Git 归档。只核对已完成的周，无需再次取数。

```sh
PYTHONPATH=src .venv/bin/python -B evidence/arch-008/2026-12-23/specialized/weekly.py --verify
```
