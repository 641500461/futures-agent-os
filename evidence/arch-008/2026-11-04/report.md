# ARCH-008 11月4日窗口收尾

结论：**完整候选时间包络已经跑完并采样，整体现场验收尚未完成。** 采样器按约于11月4日15:10:30 CST停止。原session的正式admission未执行/started_at仍null，历史记录不回写；这项程序缺口不否定实际收集到的完整夜盘、午夜和日盘证据，也不自动要求再等一天。

## 已观察的事实

- 11月3日20:55至11月4日15:00，共1083次成功只读快照；首20:55:14.410、末14:59:28.900，最大相邻间隔62.308秒，无大于65秒的采样缺口。集合竞价包络、夜盘、午夜、各段日盘/休市均有样本；这是约60秒离散采样，不能声称逐tick无缺口。
- 555个连续盘样本中554个有新鲜exact AG Q4。21:00:14仍读上一日14:59报价；夜盘开始26.112秒后恢复。531个RECOVERING样本里528个位于休市/竞价包络，另3个位于连续盘。不能把RECOVERING全部解释为休市，也不能把采样连续等同源行情连续。
- 全窗口样本保持唯一internal-main g11 ACTIVE、配置/pin匹配、控制未暂停且无stop fence。零持仓、原2订单不变；账户现金999872.61775、已实现盈亏-105、费用22.38225保持不变，仅交易日正常滚到11月4日。DB确认无新订单/成交，原2成交/3账本保留。
- 精确account/scope/instrument下，121个自然工作流：56 MARKET、56 SCHEDULE、9 SYSTEM，全部DEFERRED。348个实际LLM_PROVIDER调用均有completed回执：MainSelect117、MarketRegime115、MainSynthesize116。生产者fence的121条确定性trace单列，不计模型调用。

## 为什么没有交易

116个工作流没有技术failure_code；其模型输出DEFER，反复指出：只有采样bid/ask与研究容量，没有明确可证伪hypothesis、策略版本/时域、验证过的edge及失效/退出/保护意图；真实成交OHLCV、volume、OI缺失。研究risk capacity不等于交易许可。不能把这些结果包装为策略已证明“市场没有机会”。learning registry仍entries=[]；没有新的现场成交→平仓复盘→冻结实验→后续适用消费链。

另有**5个技术失败工作流必须排查**，不是继续等行情就能解决：09:01 TimeoutExpired（e5fd1a9e）；14:41 PROFILE_CHANGED（5b2667ec，MarketRegime失败理由为`expert qualification binding changed`，依赖Research跳过）；14:41:42、14:50:06、14:51:04三个ValueError（ff3ba5fd、75b0ca4e、a3432379）。这些流程fail closed，没有下单；ValueError仅有分类码，不能凭此断言更细根因。对应完整run_id/时间与紧凑故障字段见assessment.json。下一项是核对实际runner/profile/qualification指纹变化及异常来源，不能伪造资格、自动放宽门禁或擅自重启。

行情方面，独立只读恢复证据列出AG10条重叠outage，其中4条为开盘恢复余段、6条为实际连续盘内短缺口（约11.051–34.284秒），均已ended；AU11条独立列示，不混为AG报价失败。具体时间/交集见independent-incident-recovery.json。空仓下未见经济变化；这不能证明有仓保护的现场演练已通过。

## Acceptance裁决

| 子项 | 本次证据结论 |
|---|---|
| A01 完整合格日 | 完整时间包络/离散采样子项已有证据；原pin weekday provenance、当前官方旁证、缺开窗前最终admission/临时通知复核须保留；总体PENDING，不抹消实收证据 |
| A02 自然触发 | 自然MARKET/SCHEDULE/SYSTEM→真实Main链已证明；未见人工消息触发，heartbeat不逐次调用模型的采样/事件证据成立，最终独立验收待复核 |
| A03 专家 | 已有独立Main/Regime调用和安全DEFER；5个技术故障待查，其余交易专家因无完整候选未进入，PENDING |
| A04–A08 计划/交易/复盘/实验/后续消费 | 无自然正向链，PENDING；没有用历史成交或隔离fixture替代 |
| A09 Bot离线重连 | 未做演练，PENDING |
| A10 通知/日报 | 仅DB局部读回；当前正确conversation=futures-agent-os有134 DELIVERED、69 IN_FLIGHT、221 PENDING，非全送达证明；未做真实Bot回执/日报逐项验收，PENDING |
| A11 重启/恢复 | 已有自然行情短中断恢复事实；受控重启/有仓保护/隔离跨夜演练未执行，PENDING |
| A12 边界/独占 | 全窗口采样的独占/控制/经济事实得到支持；全项验收仍PENDING，无自动策略/权限变更 |

## 保全与后续

已在TTL前本机LOCAL_ONLY归档557个本窗口采样引用的Q4源及递归闭包，共3899份manifest及对应对象、8474707源逻辑字节，压缩包905496字节。558个distinct采样quote as_of中，唯一未命中的是20:55竞价期间沿用的前一日14:59:59.639602旧报价（不在本次窗口源筛选时间内）；源值仍在只读快照中。归档不是完整逐tick流保全；生产7天TTL/清理策略未改。清单见preservation.json，完整私密inventory与归档在.runtime/arch008-private/2026-11-04。

当前不应继续无条件被动等待。先排查5个技术DEFER的资格/runner与异常根因，明确有真实数据支持的hypothesis/strategy入口，再决定补哪段现场证据。保留本次已完成的覆盖与自治证据；必要故障演练另按既有授权边界安排。ARCH-008保持IN_PROGRESS/PENDING，不宣称收益或完整通过。

执行与重建：`.venv/bin/python evidence/arch-008/2026-11-04/assess.py`；只读RR事务查询在assessment.json留存。原始采样及旧session未覆盖。实施GPT-6.1 Sol/medium，provider开发元数据NOT_EXPOSED；产品真实回执中的model/effort按原事实记录。未修改服务、授权、配置或交易事实，未发送Bot消息。
