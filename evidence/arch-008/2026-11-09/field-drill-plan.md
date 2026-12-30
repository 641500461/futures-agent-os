# ARCH-008 现场演练范围草案（未执行、尚不可申请执行批准）

本计划仅为待授权的具体执行范围，不证明 A09/A11 通过。生产仍采用 g20、
config `cabb18f5b164…`，AG2612 一手、风险1000、原12月1日截止及研究/本机模拟边界。
不制造订单、行情、策略机会或报警，不切断整机网络、行情或数据库。

独立审查指出以下执行前缺口，未解决前不运行下列步骤：

- 暂停 delivery worker 只证明送达工作进程故障，不等于实际 Bot 交互连接离线。
  A09 的真实 Bot 离线/重连证据须有受支持、可验证的具体操作；目前未找到。
- delivery worker 生命周期的精确安全命令、路径及读回仍须核实；下文仅描述范围，
  不声称已有统一受控接口。
- Main 重启必须补齐 producer `PAUSED_NEW_OPEN`/`ACTIVE` 的 canonical 单调 generation/CAS
  转换、owner callback 及即时 UNVERIFIED 后的确认协议，不能仅执行通用 stop/start/resume。
- launchd inventory 在只读 SQL 事务结束后取得，并非数据库和操作系统原子快照。

## 已读回基线

2026-11-09 12:06:50 CST，四 worker 仍运行、账户未暂停/无 fence、空仓，历史订单2笔；
现金999872.61775、已实现-105、费用22.38225。12:08追加读回订单状态全量为 FILLED 2笔，
无 WORKING/PARTIALLY_FILLED。服务 RECOVERING，实际 AG quote 为
11:29:59；存在11:30后 CAPTURE_UNAVAILABLE，午休期间不据此宣布 READY 或永久故障。
专属 futures-agent-os Bot 作用域全量通知：134 DELIVERED/SENT、69 IN_FLIGHT、574 PENDING。
没有提供方 ACK/用户已读证明。执行前必须重新取得同一只读事务基线，不能沿用这些数量。

## 建议执行范围

1. 在下一真实连续盘且新鲜 AG2612 Q4、服务 RUNNING 后预检。确认相同唯一生产者、
   同授权/配置、空仓且零未完成订单、学习任务/通知全量计数；不满足则延期。
2. 只暂停专属 Bot 的交互/送达通道5分钟，Main、owner、行情、数据库及学习继续。
   使用既有受控 delivery worker 生命周期操作和读回，不 kill 进程、不撤销业务授权。
   留下停前/期间/恢复后精确时间、自然 run、账户事实、outbox/attempt/receipt ID。
   若5分钟内没有自然流程，恢复通道并将该证明记 PENDING，不延长或强造触发。
3. 恢复同一通道；向同一 Bot 发送一次状态/why 查询并核验真实回复，以及精确 ID 的补送。
   该项需要明确允许本次发送消息。只报告实际 SENT，不推断 PROVIDER_ACK/USER_READ。
   对比积压变化和业务订单/账本，重复通知不产生重复业务效果；未送部分保留。
4. 重新预检空仓/零挂单后，做一次 canonical 暂停新开仓→guarded stop→start→读回。
   使用 `.venv/bin/futures-agent-os operator` 既有 pause、service stop/start、resume
   接口；确切参数以当次 `--help` 及既有受控操作协议核对，不用 launchctl 绕过 Main guard。
   必须证明旧实例退出、新PID/独占性、租约与旧提案围栏、经济事实不变。
5. 仅在同配置/原授权仍有效、新进程真实新鲜 exact AG2612 Q4、RUNNING 且无阻断后，
   在本计划明确授权范围内 canonical resume，并读回 COMPLETED、unpaused/nofence。
   若任何条件不成立，保持暂停新开仓、保留保护与账本；不自动修复或扩大 scope。

零持仓演练只能证明空仓恢复，不能证明现场有仓保护连续性。跨午夜/有仓故障的隔离回放
必须单独标为 ISOLATED_SYNTHETIC；不能替代现场成交、复盘和学习链。

## 产物与验收

执行前基线、各步骤命令/返回码/实际确认、自然 trace、逐 ID 通知、经济对账及失败记录
先放私密目录。公开 Evidence 只保留必要脱敏事实，独立 GPT-6.1 Sol/medium 复核。
每个子项分别 PASS/PENDING/FAIL；整体 ARCH-008 只有全部 Acceptance 有证据才可 COMPLETE。
本计划不授权把旧交易或离线测试冒充新现场事实。
