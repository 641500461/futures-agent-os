# ARCH-008 · 生猪、聚丙烯与沪铜历史复核

2026-12-27，研究与模拟限定，ARCH-008 保持 `IN_PROGRESS`。本轮只做历史验证。没有新增周度任务，没有发送订单、调整准入、改变实际或模拟账户的风险预算。

**结论**　三个品种共 129 组，没有一组通过完整检验。沪铜收盘波动压缩后的突破最接近，但 2025 年的盈利对一个入场日敏感，年度选择也无法稳定选中这条规则。

## 阅读顺序

1. [总览与分钟敏感性](report.html) → [沪铜](products/SHFE.cu-report.html) · [生猪](products/DCE.lh-report.html) · [聚丙烯](products/DCE.pp-report.html)。用浏览器直接打开，数据内嵌，无外部脚本、账号和服务依赖。各品种可切换规则、单笔上限、成本和时段。单笔复盘可按日期检查自然时间与交易日、五分钟收盘损益及费用。每个品种同目录有内容一致的 `-result.json`。
2. [研究结论](findings.md) · [方法与使用边界](METHOD.md) · [研究原话](strategy.txt) · [规则定义](strategy.json) · [回归与复核记录](verification.json)。
3. [全部账户](summary.csv) · [年度拆分](annual.csv) · [滚动选择](choices.csv) · [预算与占仓](triggers.csv) · [相邻档增量](budget.csv) · [逐笔账](trades.csv) · [原始规则增量](pairs.csv) · [重复曲线](overlap.csv)。
4. [入场时间](timing.csv) · [逐笔差异](timing-effects.csv) · [漏单](omit-entry.csv) · [补位与资金重算](omit-group.csv) · [交割月排除](deliveries.csv) · [整笔记账](whole-trade.csv) · [共用账户](shared.csv)。

## 只读复算

在项目根目录运行。使用项目 Python 环境和 Node.js。无需开行情、运行周度服务或打开数据库。复算只比较已提交的推导档案，不会请求供应商原始 K 线，也不会向仓库写入结果。

```sh
.venv/bin/python -B evidence/arch-008/2026-12-27/focus/verify_focus.py
```

入口依次检查 18 段归档、四份逐年决定、主评估、现金与风险复核、置换、费用、导出表、共用账户、分钟档案及回放、漏单、合约排除、曲线重复、相邻档差异和四个报告。最后用 Node.js 逐一切换可选的报告组合并检查逐笔损益及本地链接，再运行本轮、前轮研究和周度维护测试。绘图检查和本轮测试可单独运行。

```sh
E=evidence/arch-008/2026-12-27/focus
node "$E/check-focus.mjs"
PYTHONPATH=src .venv/bin/python -B -m pytest -p no:cacheprovider -o addopts= -q "$E"
```

原始研究在 `2b54648` 上继续。`cfcd938` 固定计划，`c5feae2` 实现品种信号。`2c356b5`、`2722c5b`、`8f1e6e9`、`13bc813` 按顺序保存四年选择。`f77ee04` 保存推导档案，`bd23351` 保存主结果和分钟计划。随后 `ef890cd` 固定漏单方案，`3765337` 保存分钟与漏单复核，`2a29069`、`371a3ce` 固定并计算交割月对照。`f157907` 和 `2ee386a` 提供报告、校验入口与重合度核对。所有更改均为项目内的历史研究证据。
