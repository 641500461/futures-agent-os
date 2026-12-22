# 新增八品种来源核查

2026-12-09 14:24 上海时间，以本项目私有凭据和现有 TqSdk 只读订阅实测。连续十二秒，八份精确合约报价与元数据在内存完成现有标准化检查，全部通过；每份观察到 21–25 个不同来源时间戳。无订单接口调用，无历史回放，无数据库或运行配置修改。

| 品种 | 实际主力合约 | 不同时间戳数 | Tick | 乘数 |
| --- | --- | ---: | ---: | ---: |
| 螺纹钢 | SHFE.rb2705 | 25 | 1 | 10 |
| 铜 | SHFE.cu2701 | 25 | 10 | 5 |
| 白银 | SHFE.ag2702 | 25 | 1 | 15 |
| 黄金 | SHFE.au2702 | 25 | 0.02 | 1000 |
| 铝 | SHFE.al2701 | 25 | 5 | 5 |
| 锌 | SHFE.zn2701 | 22 | 5 | 5 |
| 豆粕 | DCE.m2701 | 25 | 1 | 10 |
| 玉米 | DCE.c2701 | 21 | 1 | 10 |

合约由供应方 `KQ.m@...` 当时映射确定，后续订阅固定精确合约，不将连续序列当成交对象，不自行永久换月。源产品名大小写敏感，系统规范引用可另作大写映射。SDK 行情包含双边盘口及真实累计量/持仓；本轮只保留可用性计数、时点和合约身份/参考元数据，不保留任何报价、量/持仓、费用/保证金或当日价格上下限原值。元数据的完整规则资格与执行权限均为 false。日历模板描述交易时间，不能代替有日期的交易日历。

[供应方产品页](https://www.shinnytech.com/products/tqsdk) 的版本说明之后声明已认证用户可以在自己的程序中使用 SDK 机器可读行情，禁止转售或转发。[官方行情文档](https://doc.shinnytech.com/tqsdk2/master/usage/mddatas.html) 说明期货实时行情、精确合约标识和 `get_quote` 数据字段。原始本机授权文件不改写，新建 `research-only-grant.json`：八个品种，仅 RESEARCH、LOCAL_ONLY、禁止再分发；无 LOCAL_RAW_RETENTION、REPORT_EXPORT、SIMULATION_DECISION 或 SIMULATION_EXECUTION。2027-01-01 零时上海时间为本机研究范围/2701 合约复核截止，不是供应商许可到期声明，也不延长既有 LH/I 模拟授权。

`source-use-evidence.json` 是该明确范围与公开来源说明；grant 内 evidence_sha256 为该文件原字节 SHA-256。已由现有 `load_tq_source_use_grants` 成功解析，并断言仅八类、仅 RESEARCH。运行消费者还须每次按目的与时间做准入检查，不写 raw，不转送外部渠道。

复核：`PYTHONPATH=src .venv/bin/python evidence/arch-008/2026-12-09/universe-inputs/probe.py`。必须处于实际开市且有新鲜报价；探针重读得到的是新来源时间，不能要求重现旧价格。只读订阅使用 SDK 默认本地 TqSim，其关闭日志可打印空模拟账户；没有创建或提交订单。

开发路由：父任务按 ARCH 指派 GPT-6.1 Sol / medium；本执行身份 /root/universe_inputs 的实际宿主模型及 effort 未由运行元数据暴露，记录 NOT_EXPOSED；没有推断实际档案。独立审核与运行接入由父任务收敛。本子项未改变 ARCH-008 整体状态。
