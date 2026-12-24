# 低换手波段、相对强弱和波动状态

[交互总览](report.html) · [逐品种结论](findings.md) · [数据、策略与检验方法](METHOD.md) · [验证记录](verification.json)

本地研究档案，范围为 ARCH-008，状态仍在进行中。所有现金变化均来自历史假设成交。没有生成订单，没有调用模型评审，没有将规则加入模拟准入，没有修改每周跟踪配置。当前三个观察对象是聚丙烯区间回摆、玉米周区间收复、燃料油相对聚丙烯的原价带重试。

## 读报告

从总览选账户、判断规则和初始保护。曲线可逐日检查基础和加压、延迟、按日判断、缩短持有上限的净额。设为年度择一时，只看 2023 年开始的可选结果。选择“与原规则合用（事后比较）”可查看聚丙烯两条规则共用一个账户的表现，第 58 笔对应 2026-08-07 夜盘入场、2026-08-10 交易日计入的周边沿回摆。展开逐笔明细可查看实际交割月、北京时间、入场风险、平仓原因、费用、滑点和每天的权益变动。成交时间表示用于历史撮合的 K 线起点，不能据此推断真实成交秒数。

[聚丙烯](products/DCE.pp.html) · [棉花](products/CZCE.CF.html) · [玉米](products/DCE.c.html) · [燃料油](products/SHFE.fu.html) · [黄金](products/SHFE.au.html) · [沪铜](products/SHFE.cu.html) · [生猪](products/DCE.lh.html) · [铁矿石](products/DCE.i.html) · [豆粕](products/DCE.m.html) · [豆油](products/DCE.y.html)

- [按品种和规则汇总](groups.csv)与[账户汇总](summary.csv)包含未成交、未盈利及未通过的情况。[各年](yearly.csv)、[全部执行情景](cases.csv)、[逐笔记录](trades.csv)、[分块重抽](bootstrap.csv)和[年度选择的所有候选](selection.csv)可按账户编号或品种与年份联查。
- [信号经过的各项检查](signals.csv)按账户列出。[去重开盘](opportunities.csv)按品种和保护方式合并同一合约同一开盘。一个时点可以有多条规则，也可能多空相反。[同开盘反向](same-open.csv)另按原信号状态分类。均值只基于存在撮合价格的起点，未成交的方向比较不会进账。
- [换手](turnover.csv)与[持有时长](holding.csv)按策略逐一配对，[频率汇总](frequency.csv)只纳入按周、按日两者中至少有一方成交的规则。两组净额中位数的差与各组净额差的中位数通常不同。这里对每组先相减再取中位数。另可看[各对照账户](controls.csv)和[固定做多或做空](baseline.csv)。
- [按开仓波动环境](regimes.csv)拆分盈亏，[切换前后比较](switches.csv)计算相同、失去和新增交易。[配对结果](pairs.csv)和[双腿明细](pair-legs.csv)包括只成交一腿的敞口。[原有观察策略历史对照](watches.csv)与[消失和新增交易](watch-changes.csv)独立列出。
- [交易日及主力 K 线覆盖](coverage.csv)和[每次换月](rolls.csv)分别按年度和日期列示。[读取记录](collection.json)和[离线复核](coverage.json)仅含派生统计。根目录下的 CSV 使用元，程序内及 JSON 金额为分，百分比列以百分数表示。
- [相同入场下的保护方式](protection.csv)和[每笔正反方向](protection-entries.csv)核对两套距离以及原始预算。[退出时间或金额改变的成交](duration-change.csv)区分了同一根 K 线但不同成交价的情形。
- [聚丙烯周内判断日](pp-timing.csv)、[资金竞争](pp-capacity.csv)、[交易变动清单](pp-changes.csv)、[组合检验](pp-review.csv)、[月度净额](pp-months.csv)与[组合账本](pp-ledger.csv)只作事后研究。这 6 张表与 220 项固定方案分别看。

## 离线复核

在仓库根目录，使用匹配的项目虚拟环境和路径中的 Node.js。

```sh
.venv/bin/python -B evidence/arch-008/2026-12-24/medium/verify_medium.py
```

[复核入口](verify_medium.py)只读取提交的年度结果、上一轮项目内资料、成本及交易日定义。隔离掉运行中的账户、网络授权和周度状态。它核对合约、时点、费用、期限和风险，重算每年的选择、全部账户、双腿、状态切换及观察策略，逐文件比较生成内容，独立读回 CSV，执行每个页面上的交互和专项测试。压缩文件比较解压后的字节。脚本不拉取原始行情，也不生成新的周度结果。

[采集入口](medium_collect.py)仅是原始取数记录，需已有的本机授权。离线复核不启动它。原始 K 线未入库，完整重做从行情到派生成交的第一步仍需原授权和相同历史版本。以 [use.json](use.json) 和[先前的波段资料](../../2026-12-23/swing/README.md)界定范围。不要把项目外数据、其他研究库或新一周的行情混入这次比较。

## 每周新增数据

继续使用[已有的项目周度维护](../../2026-12-23/specialized/README.md)和[三条优先观察规则](../../2026-12-23/session-study/watch.md)。当前历史到 2026-12-21 截止。聚丙烯、玉米新数据从 12 月 24 日交易日起计分，燃料油与共用资金对照从 12 月 25 日计分。首个完整周最早在上海时间 12 月 26 日处理。可在原工作区只读复核已落盘的周度状态。

```sh
PYTHONPATH=src .venv/bin/python -B evidence/arch-008/2026-12-23/specialized/weekly.py --verify
```

周度结果位于本机 `.runtime/arch008-weekly/`，不能把仍在形成的本周视为零收益，也不能把本轮已见历史计入新样本。
