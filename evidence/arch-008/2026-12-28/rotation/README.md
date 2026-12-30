# ARCH-008 · 从三个重点品种到十个品种

2026-12-28，项目内历史研究。研究及模拟限定，ARCH-008 仍为 `IN_PROGRESS`，独立验收待进行。周度观察与该历史切片分开。

## 看结果

[总览与品种数量对照](report.html) · [结论与数字解读](findings.md) · [回测方法](METHOD.md) · [验证记录](verification.json)

[沪铜](products/SHFE.cu-report.html) · [生猪](products/DCE.lh-report.html) · [聚丙烯](products/DCE.pp-report.html) · [棉花](products/CZCE.CF-report.html) · [玉米](products/DCE.c-report.html) · [燃料油](products/SHFE.fu-report.html) · [黄金](products/SHFE.au-report.html) · [铁矿石](products/DCE.i-report.html) · [豆粕](products/DCE.m-report.html) · [豆油](products/DCE.y-report.html)

直接用浏览器打开 HTML，脚本和数据均在本地。每页有同内容的 `-result.json`。总览对比相同资金、规则和预算下的品种数量，单品种页可选择规则、费用及交易查看决策时点、交割月和盘中路径。另见[按各品种实际研究预算比较](watchlist.csv)及[十种相对三种的机会变化](watchlist-changes.csv)。

## 从信号追到成交

| 问题 | 表格 |
|---|---|
| 用的哪些交易日，如何换月 | [覆盖](coverage.csv) · [全部切换](rolls.csv) · [分段记录](collection.json) |
| 哪些交易被拦住 | [每个交易日与状态](triggers.csv) · [信号、预算与最早入场](signals.csv) · [成交和拦截计数](summary.csv) |
| 扣费后还剩多少 | [独立逐笔账](trades.csv) · [执行情景](cases.csv) · [费用日期敏感性](dated.csv) · [年度和半年](annual.csv) |
| 规则变化有没有增益 | [配对变化](pairs.csv) · [入场日变化](effects.csv) · [沪铜时点](copper.csv) · [沪铜漏单](miss.csv) · [生猪分支](hog.csv) · [聚丙烯换手](pp.csv) · [同等信号数对照](thinning.csv) |
| 离开最好阶段还能否盈利 | [逐年选择](choices.csv) · [2023 年起重新起算](recent.csv) · [连续 252 日](windows.csv) · [年份与合约剔除](delivery.csv) · [区块下界](blocks.csv) |
| 扩大品种范围有何影响 | [同预算共用资金](shared.csv) · [共用逐笔账](shared-trades.csv) · [增量](shared-changes.csv) · [逐个排除](leave-market.csv) · [各自持有本金](independent.csv) |
| 三种的选择有多重要 | [规模对比](sizes.csv) · [所有组合](subsets.csv) · [新增一个品种](additions.csv) |
| 每种使用自己的规则和预算时怎样 | [共用资金](watchlist.csv) · [逐笔账](watchlist-trades.csv) · [各品种贡献](watchlist-markets.csv) · [信号日与成交周](watchlist-flow.csv) · [占仓替代](watchlist-changes.csv) |

单持仓与双持仓的差别另见[两个不同品种同时持仓的历史对照](capacity.csv)、[品种范围净变化](capacity-change.csv)和[事后诊断计划](capacity-plan.json)。诊断在初步结果出现后提出，沿用相同信号、单品种预算和组合计划风险上限。

## 本轮记录

[用户问题](strategy.txt)与[原研究计划](strategy.json)在 `2b9bd11` 固定，基于 `8ade4bf`。`9a61405` 记录采集与回放，`03630be` 记录选择方法。读取本轮下一年行情前先提交上一年末可做出的决定，见 [2023](decisions/2023.json.gz)（`5d1c88c`）、[2024](decisions/2024.json.gz)（`32eb9f5`）、[2025](decisions/2025.json.gz)（`f44fb32`）和 [2026](decisions/2026.json.gz)（`e61dc1b`）。所有年份都曾在前轮出现，不能把这些决定当作首次样本外验证。

[诊断](diagnostics.json)在 `7201f91` 固定，[品种数量枚举](universe-plan.json)在 `059b267` 固定，[按品种预算的对照](application-plan.json)在 `ac8be4b` 固定。后两项在分段采集期间新增，仅用于解释范围和机会成本，不用于修改候选、预算或交易资格。

## 本机离线复算

在项目根目录运行。使用仓库 Python 环境和 Node.js，不需要行情账号、模型、数据库或本机周报。主程序按顺序只读检查分段推导档案、逐年决定、评估、资金竞争、审计、剔除诊断、全组合、表格和交互报告。最后执行本轮及相关研究与周度维护测试。[导出账单核对](test_rotation_cash.py)直接读取基础与加压两种成本的 CSV，以十进制逐笔重算 226 个独立资金情景、72 个统一规则共用情景和 36 个分品种共用情景。不同情景下同一笔交易可能重复，不能视为独立样本。

```sh
.venv/bin/python -B evidence/arch-008/2026-12-28/rotation/verify_rotation.py
```

只查交互数据与专项测试时可运行下列命令。

```sh
E=evidence/arch-008/2026-12-28/rotation
node "$E/check-rotation.mjs"
PYTHONPATH=src .venv/bin/python -B -m pytest -p no:cacheprovider -o addopts= -q "$E"
```

周报另走项目原有入口。本机已有启用标记且没有暂停时，原维护任务在上海时间周六零点后才能纳入截至周五的行情。聚丙烯区间回摆 0.10% 与 0.15% 平行观察，玉米周区间收复和燃料油相对聚丙烯的原价带重试照旧。此次历史研究没有把新品种或新规则加入周度优先策略。见[本机周报和只读复核命令](../../2026-12-24/spread/README.md)。
