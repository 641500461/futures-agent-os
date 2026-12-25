# 十品种多周期历史研究与每周新增验证

[十品种总览](report.html) · [研究结论](findings.md) · [研究口径](METHOD.md) · [验证记录](verification.json)

ARCH-008 保持进行中。本批只做历史分析和周度对账。使用固定脚本生成候选、校验现金和记录不可成交原因，不调用产品模型，不把任何回测结论写入模拟或实盘权限。

## 怎样读结果

1. [品种对照](products.csv)列出品种特性、成交阻碍和回看展示项。[主结果](primary.csv)保留全部 70 条预算内规则，包含零成交和亏损。某一品种没有盈利规则时，展示项为有成交规则中亏损最少的一个。
2. [资金与稳定性](summary.csv)、[分年](yearly.csv)、[分情景](scenarios.csv)、[年度候选](annual-choice.csv)和[逐笔明细](trades.csv)区分资金口径。标记为“独立一手”的比较能超出原风险预算，不可用于准入。10 个单品种页面都能离线查看。
3. [主力与后月覆盖](coverage.csv)、[分年覆盖](coverage-by-year.csv)、[实际换月](rolls.csv)、[后月缺口证据](secondary-coverage.json)、[五分钟复核](five.csv)、[成交差异](execution-differences.csv)与[路径核对](path-audit.json)说明数据边界。主方案不会用一个月的收盘价代替另一个月的开盘价。
4. [未成交原因](opportunities.csv)、[日内和波段归因](attribution.csv)、[原价带再试一次](retry-robustness.csv)、[同日方向检验](direction.csv)、[同日逐笔](direction-trades.csv)和[历史周分布](weekly-history.csv)分别回答为什么没成交、持仓跨日是否有帮助、收益是否依赖选时和方向。
5. [亏损超限](overruns.csv)、[额外预留](reserves.csv)、[预留前后](reserve-effect.csv)、[共用资金](common-capital.csv)、[分年条件选择](conditional.csv)、[相似周方案](analog.csv)都是历史对照，不修改原研究的准入和仓位。
6. [原请求](strategy.txt)、[固定策略](strategy.json)、[数据口径](use.json)、[原研究](../swing/README.md)。CSV 金额以元表示。派生账本的金额为整数分，收益率等含百分比字段以百分数表示。报告中的净额均为完整对应区间累计值。

|品种|页面|详细记录|
|---|---|---|
|聚丙烯|[查看](products/DCE.pp.html)|[数据](products/DCE.pp-result.json)|
|棉花|[查看](products/CZCE.CF.html)|[数据](products/CZCE.CF-result.json)|
|玉米|[查看](products/DCE.c.html)|[数据](products/DCE.c-result.json)|
|燃料油|[查看](products/SHFE.fu.html)|[数据](products/SHFE.fu-result.json)|
|黄金|[查看](products/SHFE.au.html)|[数据](products/SHFE.au-result.json)|
|沪铜|[查看](products/SHFE.cu.html)|[数据](products/SHFE.cu-result.json)|
|生猪|[查看](products/DCE.lh.html)|[数据](products/DCE.lh-result.json)|
|铁矿石|[查看](products/DCE.i.html)|[数据](products/DCE.i-result.json)|
|豆粕|[查看](products/DCE.m.html)|[数据](products/DCE.m-result.json)|
|豆油|[查看](products/DCE.y.html)|[数据](products/DCE.y-result.json)|

## 离线复核

在项目根目录使用项目自带的 Python 环境和本机 Node.js。按品种串行运行，限制内层数学库为一个线程。使用已经提交的派生记录，无须重新下载 K 线或读取周报目录。

```sh
T=evidence/arch-008/2026-12-23/specialized
.venv/bin/python -B "$T/verify_specialized.py"
```

`--primary-only` 只重放主研究、分年选择、同日方向、历史周度演练、相似周选择、311 个历史周五的逐周核账和测试。完整命令还重算 5 分钟执行差异、补充检验、全部导出、逐笔现金和图表交互。它检查已保存的 18 个主窗口、24 个复核窗口的版本和覆盖以及派生结果。原始行情仅在取数时驻留内存，离线命令不能独立证明数据商原始报价。独立取数需本地合法授权、相同版本和同期日历。取数命令、原始批次时间和派生记录分别见[验证记录](verification.json)、[主窗口](collection.json)与[五分钟窗口](subbar-collection.json)。不要用新的批次时间替换原实验记录。

## 本机周报怎样更新

聚丙烯区间回摆增加 [0.10% 和 0.15% 同起点对照](../../../../.runtime/arch008-weekly/priority-pp-risk.csv)。两档于 2026-12-25 交易日从空仓开始，各用 100 万元，按当时权益比例和每笔 1,000 或 1,500 元上限中较低者核算。分别计算聚丙烯独立账户和三条策略共用账户、基础与加压成本，每周共八行。[信号处理](../../../../.runtime/arch008-weekly/priority-pp-signals.csv)列出适用限额、占仓、资金和价带等结果。周报说明聚丙烯独立账户本周及累计可判断日、信号数、两档同时检查次数、只通过 0.15% 的信号和对应成交。占仓时未检查的信号不计入共同预算样本，另按实际开仓日说明新增和移除。聚丙烯原有观察和玉米依然从 12 月 24 日起计分，燃料油双腿的原预算与一次重试不变。对照复用相同周记录。另见[历史对照和期限策略研究](../../2026-12-24/spread/findings.md)，其中的期限策略未加到周报。

最新要求优先跟踪聚丙烯区间回摆、玉米周区间收复和燃料油相对聚丙烯顺势的原价带重试版。[周报首页](../../../../.runtime/arch008-weekly/weekly.md)显示三条规则，[逐周明细](../../../../.runtime/arch008-weekly/priority.csv)每周每条各有基础和成本加压两行，首周到期前只有表头。手续费和滑点只按当期实际模拟开平仓收取，未平仓部分按最新交易日收盘更新。燃料油与聚丙烯各一手，10:30 未在原价格范围内匹配或无成交时才在 10:45 再试一次。重试绝不绕过事前预算或新开第二组仓位。与只试一次的对照从 12 月 25 日同一起点独立建账，差额包括对后续持仓的影响。三条跟踪均复用已核对的周记录，保留其余对照，不另取数、不改参数。

三条观察策略的[历史未成交原因和资金冲突](../session-study/watch.md)按当时资金、持仓和报价核对。周报首页显示本周信号去向，每条信号按最终结果只计一次，燃料油重试另列。另从 2026-12-25 起，仅用这三条策略的相同记录，比较同一笔资金只做聚丙烯和玉米、加入燃料油、加入燃料油且允许一次重试的差异。[共用资金明细](../../../../.runtime/arch008-weekly/priority-capacity.csv)包含交易冲突和持仓浮动，未改变三个独立账户的信号和计分日。

[周报](../../../../.runtime/arch008-weekly/weekly.md) · [各周变动](../../../../.runtime/arch008-weekly/weekly-changes.csv) · [同起点重试对照](../../../../.runtime/arch008-weekly/weekly-retry.csv) · [最近状态](../../../../.runtime/arch008-weekly/status.json)

以上链接只在已启用的本机工作区有效，目录由 Git 忽略。现有本机行情维护任务每 86,400 秒尝试一次。它成功处理既有行情目录、保留天数为七天并检测到本机启用记录时，才会调用独立的 `weekly.py --due`。没有新增定时任务，没有调整清理策略。核验失败不改变清理结果，两者日志与退出状态分开。研究子进程使用项目 Python，限制为单线程数学库，有 900 秒总超时。不要为了核验运行清理命令。

- 上海时间周六零点起，上一个周五结束的交易周可以补齐，实际时间为此后首次成功的维护。按交易所日历处理夜盘、跨年和整周休市。每次最多连续补四周。本机离线、休眠或错过维护后，在下一次成功运行时从最后一份完整记录继续。
- 只用 K 线。主方案从 2026-12-24 交易日计入新样本，70 条新规则与两条上轮规则分别按基础、加压、延迟、延迟并加压重放。独立重试对照从 12 月 25 日起。首份周报最早在 12 月 26 日更新。历史演练和 12 月 22、23 日的衔接数据不计入样本。
- `weeks/YYYY-MM-DD.json.gz` 是完整周记录。对照已有持仓，从最早一笔未平候选入场日开始核对重叠日期，补齐日线和周线所需历史。未平仓只记持仓变化与已发生的费用。年末按交易日历和固定规则处理。周内没有新交易日则保持原资金和持仓。
- `weekly-changes.csv` 的本周净变化为已实现变化加浮动变化。平仓会把上周已经记录的浮动移出。累计最大回撤包含空仓日，累计去前三笔只针对已平仓。各组持仓和收益独立，不能相加。原信号、持仓冲突、预算、保证金、越界、无量和开仓逐项对平。空仓可判断但无信号、条件不可用、占仓按交易日另列。
- `WAITING` 表示首周尚未结束。`CURRENT` 表示已追平已结束的周。`BACKFILL_PENDING` 表示仍有更早的周待补。`ERROR` 保留最后成功周，下一次继续尝试。`BLOCKED` 表示遇到授权或额度异常，停止取数并在本机记录阻塞标记。仅在核实数据权限恢复后移开该标记。手动暂停可在该目录放置 `PAUSE`，恢复时移开它。没有启用文件的其他工作区不运行周度核验。
- 如需复核本机状态，可执行下列两条命令。第一条只重放已保存的周。第二条仅在本地已启用且有已结束的交易周时取数。两者都不调用清理、不下单、不发送消息。

```sh
T=evidence/arch-008/2026-12-23/specialized
PYTHONPATH=src .venv/bin/python -B "$T/weekly.py" --verify
PYTHONPATH=src .venv/bin/python -B "$T/weekly.py" --due
```

[历史四周演练](weekly-test.json)覆盖跨周未平持仓和国庆休市。另用[全部历史周五](week-replay.csv)按周截断既有派生记录，验证持仓浮动、开平与成本是否逐项吻合。只有四周演练按周独立请求了历史行情，311 周重算仅用已有记录。首个未来完整周尚未到达，后续授权、行情质量及本机维护是否成功仍需以实际周记录为准。
