# ARCH-008 · 十品种多周期波段研究

[交互报告](report.html) · [分品种结论](findings.md) · [方法与假设](METHOD.md) · [验证记录](verification.json)

**范围为 2021-01-04 至 2026-12-21。** 本地历史研究，初始资金从本期开始。确定性脚本选择并计算，未调用模型或交易服务，未改变现有模拟状态。所有输出保留在本项目本地。数据使用范围见[行情说明](../../2026-12-22/variety-research/historical-use.json)。

## 如何看报告

- 打开[十品种报告](report.html)，先看通过非统计条件的规则，再比较逐年选出的策略。点品种、规则或日期可检查该路径的成本、日末净额、主情景交易、日历年表现、规则筛选和压力对照。时间均为上海时间。遇到跨夜交易，开仓时刻所在的自然日可能早于交易日。
- “单笔预算限制”反映一手是否能按原风险限额进入历史模拟。“独立一手研究”仍检查保证金，另列事前超预算和实际超限。全期回看使用了未来表现进行描述排序。事前选择看逐年与固定入选后的跟踪。
- “盘中结构”始终采用预算限制，使用 5 分钟开盘执行。点选此处的规则会切换回预算口径。“同开仓日内净额”仅改变离场。九情景之后的“独立日内平仓”会按当日清仓重新寻找后续开仓，两者的交易次数可以不同。
- 切换“曲线对照”也会同步切换滚动十二个月的统计。查看最低净额及连续低于权益前高的交易日数，避免只看自然年。首日收益按日末记账，跨交易日笔数按交易所交易日计算，一笔交易从晚间持到次日早盘可能仍属于同一交易日。
- 页面不请求行情或网络资源。请使用支持浏览器内 gzip 解压的本地浏览器。只看表格时可以直接打开下列 UTF-8 CSV。金额列单位为人民币元，百分比列已乘 100。底层 JSON 账本的金额单位为分。

单品种入口　[聚丙烯](products/DCE.pp.html) · [棉花](products/CZCE.CF.html) · [玉米](products/DCE.c.html) · [燃料油](products/SHFE.fu.html) · [黄金](products/SHFE.au.html) · [沪铜](products/SHFE.cu.html) · [生猪](products/DCE.lh.html) · [铁矿石](products/DCE.i.html) · [豆粕](products/DCE.m.html) · [豆油](products/DCE.y.html)

## 证据索引

|需要核对的问题|文件|
|---|---|
|每个品种跑到哪年、哪些交易日和交割月？|[年度覆盖](coverage.csv) · [批次汇总](scope.json) · [换月记录](rolls.csv)|
|固定规则、逐年选择与其他对照是否盈利？|[主表](summary.csv) · [年度与半年](yearly.csv) · [九情景](scenarios.csv) · [通过条件](review.json)|
|什么时候选的规则，选完以后怎么样？|[训练条件](training.csv) · [年度选择与实际表现](choices.csv) · [逐年冻结记录](selection/)|
|为何有信号但没有成交？|[事前风险分布](risk.csv) · [逐信号去向](proposals.csv) · [所有方法的交易日分类](filters.csv) · [两个重点规则的半年条件](focus-activity.csv)|
|收益来自进场时点还是市场方向？|[时点移位](phase.csv) · [持续做多、持续做空](controls.csv) · [扩大比较范围后的统计下界](correction.csv)|
|一笔交易如何扣费？|[主研究成交流水](trades.csv) · [5 分钟复核对照](five.csv) · [独立时钟首轮错误及处理](five-first-attempt.json)|
|独立资金合计和单账户有什么差异？|[十份独立资金合计](combined.csv) · [单账户](single.csv) · [单账户逐笔](single-trades.csv) · [成本敏感性与分合约贡献](capital-study.json)|
|按局部价格结构止损，隔夜有无增益？|[追加规则](structure.csv) · [含独立日内的十情景](structure-cases.csv) · [追加逐笔](structure-trades.csv)|
|开仓后几天贡献多少收益，换个起始月会亏多少？|[分段损益、滚动十二个月与低于前高时长](duration.csv)|
|怎么固定条件并复算？|[主方案](plan.json) · [附加对照](comparisons.json) · [复核方案](five-minute.json) · [盘中结构方案](structure-plan.json) · [资金诊断](diagnostic-plan.json)|

[逐信号去向](proposals.csv)每行属于一条固定规则的独立账本。同日多种规则可重复出现，不能当作一个账户可以一起交易的订单。先检查已持仓或当日已退出，未进入预算检查时上限为空。[半年条件](focus-activity.csv)按先后列出逐级剩余的交易日数。聚丙烯依次检查十日趋势效率、三日单边位移、二十日区间位置，最后看末刻钟反转。玉米依次检查周边界收回、日内收盘位置、末小时方向，第三步即为方向信号。

## 不连接行情服务的复算

从仓库根目录执行。使用现有虚拟环境与 Node 22，保留相对目录结构。以下命令只读取仓库中的代码和派生文件。无需行情凭据、本机原始行情、模型、数据库、图形界面或运行中的模拟进程。

快速核对两套逐笔账本及专项测试。

```sh
S=evidence/arch-008/2026-12-23/swing
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
.venv/bin/python -B "$S/verify_swing.py"
.venv/bin/python -B "$S/verify_structure.py"
.venv/bin/python -B -m pytest -o addopts='' -p no:cacheprovider -q "$S"
```

完整复算沿用上述变量。所有检查都需要与已经记录的结果相同。重采样固定种子，比较压缩记录时使用解压后的内容。完整检查对 CPU 时间有主动限速。

```sh
set -e
.venv/bin/python -B "$S/swing_tape.py"
.venv/bin/python -B "$S/swing_fit.py" --check
.venv/bin/python -B "$S/swing_eval.py" --check
.venv/bin/python -B "$S/swing_eval.py" --timing --check
.venv/bin/python -B "$S/swing_export.py" --check
.venv/bin/python -B "$S/verify_swing.py"
.venv/bin/python -B "$S/capital_study.py" --check
.venv/bin/python -B "$S/signal_trace.py" --check
.venv/bin/python -B "$S/five_check.py" --check
.venv/bin/python -B "$S/structure_export.py" --check
.venv/bin/python -B "$S/verify_structure.py"
.venv/bin/python -B "$S/audit_coverage.py" --check
.venv/bin/python -B "$S/swing_duration.py" --check
.venv/bin/python -B "$S/swing_dashboard.py" --check
node "$S/check-dashboard.mjs"
```

### 数据界限

- 主研究的 [tapes](tapes/) 保留决策前特征、一手风险与各预定义情景的逐日损益变化。先重算信号，账户决定可参与后才读取退出结果。日历和交易月使用上轮 2021 年范围内的[派生记录](../risk-first/known.events.json.gz)。行情和计费配置参见[上一轮绑定](../../2026-12-22/variety-research/sources.py)。
- [5 分钟派生差额](five-derived.json.gz)与[结构规则派生记录](structure-input.json.gz)用于精度和追加规则的复算。完整离线检查能够验证信号筛选、账户、费用和报表。重建历史原生 K 线仍需相同权限和市场数据。本地离线包没有提供原生价格序列。
- [gather.py](gather.py)、[native.py](native.py) 和 [fine_collect.py](fine_collect.py) 是创建派生资料的受限读数入口，普通复算不运行它们。它们使用已有授权范围内的本地输入和服务，在历史权限过期、被拒绝或数据校验失败时停止。`--assemble` 用于首次装配本地派生结果，复算时不需要。
- [验证记录](verification.json)说明源代码版本、运行环境、检查范围以及未完成的独立复核项。研究结果不写入实盘、模拟策略准入或业务状态。
