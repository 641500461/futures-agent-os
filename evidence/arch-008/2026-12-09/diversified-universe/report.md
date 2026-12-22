# 分散板块的八品种只读来源核验

2026-12-09 14:34:44–14:34:59 上海时间，以本项目凭据取得实际新鲜行情，八个供应方主力映射及精确合约标准化全部通过。FU 和 CF 的实际源可用，无需探测 BU/SR 备选；没有执行历史回放、调用模型、修改 SQL 或安装配置。

| 品种 | 板块 | 当时实际主力合约 | 十二秒内不同来源时间戳 |
| --- | --- | --- | ---: |
| 黄金 | 贵金属 | SHFE.au2702 | 25 |
| 铜 | 工业金属 | SHFE.cu2701 | 24 |
| 燃料油 | 能源 | SHFE.fu2701 | 24 |
| 聚丙烯 | 化工 | DCE.pp2701 | 25 |
| 豆粕 | 蛋白粕 | DCE.m2701 | 25 |
| 豆油 | 油脂 | DCE.y2705 | 15 |
| 玉米 | 谷物 | DCE.c2701 | 25 |
| 棉花 | 软商品 | CZCE.CF701 | 13 |

这里只证明当前来源可用与合约身份，不证明策略收益或完整交易资格。真实买卖盘、价格上下限及元数据先在内存通过既有 `normalize_tq_quote` 和 `normalize_tq_contract_metadata`；落盘仅保留身份、时间、可用性计数和 Tick/乘数/交易时段/到期参考。无买卖价、最新价、成交量/持仓量、当日价格上下限或费用/保证金原值落盘。十三条来源时点仍足以验证棉花不是静态空订阅。

`CZCE.CF701` 是供应商实际精确合约标识，交割年月由本次供应商 metadata 确认，不根据三位代码猜年代。主力映射只用于本次发现，`monitor-config-candidate.json` 固定本次精确合约；新运行不得静默自动换月。实际源符号大小写遵循供应商，系统规范引用为大写。

公开供应方依据沿用 [TqSdk 产品页](https://www.shinnytech.com/products/tqsdk) 对已认证用户自己程序内使用机器可读行情、禁止转售/转发的明示说明及 [官方行情文档](https://doc.shinnytech.com/tqsdk2/master/usage/mddatas.html)。新 `research-only-grant.json` 只包含所选八品种、RESEARCH、LOCAL_ONLY；没有 LOCAL_RAW_RETENTION、REPORT_EXPORT、SIMULATION_DECISION、SIMULATION_EXECUTION 或再分发授权。证据来源 `source-use-evidence.json` 原字节 SHA-256 与 grant 绑定。

2027-01-01 00:00 上海时间是独立只读观察的本机范围及精确合约复核截止，不是声称供应方许可届时到期；不改变 LH/I 既有模拟授权或飞书范围。候选文件未安装，原运行配置保持。

核验：现有 grant loader 成功解析八品种 RESEARCH-only；文件证据 hash、八合约身份、八份 PASS 和无原始行情字段断言通过，探针语法通过。实际源可在开市期执行 `PYTHONPATH=src .venv/bin/python evidence/arch-008/2026-12-09/diversified-universe/probe.py` 重查；结果是下一次新鲜来源，不复现旧市场值。探针默认 SDK 本地 TqSim 退出时可输出空账户统计，无订单调用。

执行身份 `/root/universe_inputs`，父任务按 ARCH 指派 GPT-6.1 Sol / medium；实际宿主模型及 effort 元数据未暴露，记录 NOT_EXPOSED。独立审核及实际安装由父任务收敛。ARCH-008 整体状态未由本子项改变。
