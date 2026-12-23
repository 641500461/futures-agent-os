# ARCH-008　十品种分时段回测与三条周度跟踪

[打开交互总览](report.html) · [研究结论](findings.md) · [研究方法及局限](METHOD.md) · [本次需求](strategy.txt) · [固定规则与评估条件](strategy.json) · [复核记录](verification.json)

## 本机每周看哪里

[本机周报](../../../../.runtime/arch008-weekly/weekly.md) · [三条策略逐周明细](../../../../.runtime/arch008-weekly/priority.csv) · [同一笔资金下的对照](../../../../.runtime/arch008-weekly/priority-capacity.csv) · [历史参照](watch.md)

前三个链接是本机专用文件，新的 Git 副本没有运行时目录。周报顶部优先看聚丙烯区间回摆、玉米周区间收复、燃料油相对聚丙烯的原价带重试。先看最后成功的周五，再看本周信号、占仓、预算、价格、无量、平仓、浮动和已发生费用。首周未结束前表格不会显示模拟的新增盈利。原有维护在成功完成本机行情目录维护、七天保留策略及启用条件满足后尝试补齐整周，最早 2026-12-26 开始处理截至 12 月 25 日的一周。单次最多补四周，休市也按日历前进。未增加系统计划、外发提醒或额外交易权限。更多说明见[现有周报流程](../specialized/README.md#本机周报怎样更新)。

## 浏览十个品种

每个页面可以切换 10 条固定策略、5 条年度估计及 1 个年度选择对照。曲线按日末盯市，选择交易可以复核持仓内每日变化、费用和退出原因。总览和单品种 HTML 都内嵌数据，可离线浏览。页面里的 CSV 和 Markdown 链接需要保留当前目录结构。

| 品种 | 离线页面 | 逐项数据 |
|---|---|---|
| 聚丙烯 | [DCE.pp](products/DCE.pp.html) | [记录](products/DCE.pp-result.json) |
| 玉米 | [DCE.c](products/DCE.c.html) | [记录](products/DCE.c-result.json) |
| 燃料油 | [SHFE.fu](products/SHFE.fu.html) | [记录](products/SHFE.fu-result.json) |
| 棉花 | [CZCE.CF](products/CZCE.CF.html) | [记录](products/CZCE.CF-result.json) |
| 黄金 | [SHFE.au](products/SHFE.au.html) | [记录](products/SHFE.au-result.json) |
| 沪铜 | [SHFE.cu](products/SHFE.cu.html) | [记录](products/SHFE.cu-result.json) |
| 生猪 | [DCE.lh](products/DCE.lh.html) | [记录](products/DCE.lh-result.json) |
| 铁矿石 | [DCE.i](products/DCE.i.html) | [记录](products/DCE.i-result.json) |
| 豆粕 | [DCE.m](products/DCE.m.html) | [记录](products/DCE.m-result.json) |
| 豆油 | [DCE.y](products/DCE.y.html) | [记录](products/DCE.y-result.json) |

## 用表格复核

- [全量结果](summary.csv)、[逐年盈亏](yearly.csv)、[执行情景](cases.csv)、[逐笔现金](trades.csv)、[同入场退出方式比较](comparison.csv)
- [按净额和成本拆分](attribution.csv)、[不重复时点](clocks.csv)、[实际超出预算的交易](overruns.csv)
- [分年覆盖](coverage.csv)、[换月](rolls.csv)、[区块重采样](bootstrap.csv)、[跨策略同步检验](joint.csv)、[年度择一](selection.csv)、[年度估计](models.csv)
- [往年跳空预留](carry-rates.csv)、[可否改做日内](carry-effect.csv)、[逐笔预留和成交](carry-trades.csv)
- [方向确认](confirmation.csv)、[确认后的执行情景](confirmation-cases.csv)、[确认对照明细](confirmation-trades.csv)
- [历史周度盈亏](watch-history.csv)、[未成交原因](watch-flow.csv)、[资金冲突](watch-capacity.csv)、[加入燃料油前后](watch-delta.csv)、[组合交易](watch-trades.csv)、[组合逐周核对](watch-capacity-weeks.csv)

CSV 金额为元，派生数据和账本的内部货币字段以分计。所有推断仅适用于当前项目的十个品种和研究设定。历史盈利无法保证未来表现。

## 离线复验

在项目根目录、具有相同依赖版本的项目 Python 环境和本机 Node.js 下运行以下命令。过程按顺序重算，不读取凭据、不请求行情、不修改周报进度。

```sh
H=evidence/arch-008/2026-12-23/session-study
.venv/bin/python -B "$H/verify_session.py"
```

程序检查派生现金路径和覆盖，按年度重拟合并核对固定参数，重算所有账本、导出表、历史周报和图表数据。再独立读取 CSV 核对资金、从总览和十个单品种页面执行交互脚本及本地链接检查，最后跑针对研究和周维护的测试。复验从已提交的派生记录开始，不能替代原生行情重新取数。原生行情不随仓库分发。一次性采集代码不属于离线复验或每周跟踪入口。每日维护不会重新执行多年回测。

仅需核对这台机器已写入的完整周时，使用既有流程的只读复验命令。

```sh
T=evidence/arch-008/2026-12-23/specialized
PYTHONPATH=src .venv/bin/python -B "$T/weekly.py" --verify
```
