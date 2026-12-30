# ARCH-008 五项技术失败修复报告

**技术修复子项COMPLETE；独立最终结论[ACCEPT_TECHNICAL_REPAIR_ONLY](independent-final-repair-review.json)。g13 ACTIVE及canonical resume已恢复，ARCH-008整体仍IN_PROGRESS/PENDING。** 本修复不启动新的现场观测，不追认或删除11月4日原五项失败。

原五项失败及证据强度如下，完整引用见[诊断](diagnosis.json)。历史程序没有保留异常文本和栈的地方，以下明确区分控制流推断与真实留存的原因。

| 现场时间 CST / run | 真实记录与诊断 | 修复 |
|---|---|---|
| 09:01:06 / `e5fd1a9e-ccbc-5c3b-bea8-69e119550d31` | `TimeoutExpired`，模型trace及binding均空。零trace路径上唯一会抛此类异常的子进程是2秒runner `--version`探针；因此判为pre-provider探针超时的控制流推断，没有原始command/栈可恢复，不能称LLM生成超时。 | 仅此探针TimeoutExpired最多重试一次，每次2秒；持续失败记录脱敏`RUNNER_VERSION_PROBE_TIMEOUT`、role/stage，仍不调用provider。 |
| 14:41:18 / `5b2667ec-d851-5e67-af00-855b58a8622c` | Main实际完成，其后market_regime明确记录`expert qualification binding changed`；最终验证覆盖为`PROFILE_CHANGED`。真实runner已从资格版本alpha.5.1漂移至alpha.6，原fail-closed正确。 | 保留首个资格失败及角色/阶段，新增有效可执行文件身份；仅经全新精确资格和独立激活后恢复。 |
| 14:41:42 / `ff3ba5fd-9269-57bb-b01c-3238da7fe710` | 原记录仅`ValueError`、零模型trace。结合持续runner版本漂移、相同Main绑定及离线复现，强支持首轮资格拒绝；没有历史原始异常文本，不能冒称恢复该文本。 | 首轮资格漂移明确记录`EXPERT_QUALIFICATION_CHANGED`及`main_select/QUALIFICATION_RESOLVE`，不放宽资格。 |
| 14:50:06 / `75b0ca4e-e9b5-5442-ae49-1aba16c0ef93` | 同上，历史因果链为有证据支持的控制流推断。 | 同上。 |
| 14:51:04 / `a3432379-9acb-516e-b75e-ee849e5c1d90` | 同上，历史因果链为有证据支持的控制流推断。 | 同上。 |

配置的runner原是328字节shell launcher；launcher SHA不变，但其相对exec目标是269004816字节Mach-O。当前真实版本alpha.6与旧资格alpha.5.1不符，mtime为14:27:36 CST仅是文件时间，不能据此断言安装时刻。新identity同时绑定launcher、有效可执行文件SHA和路径、实际版本，并检测探针期间字节变化。已完整复制官方CodexCLI.app到本地固定hash目录，配置直接指向该副本的可执行文件；此副本不会随原ChatGPT应用自动更新。旧资格不改写，也没有自动续资格、跳过版本核验、切换模型或扩展图/owner截止。

9项新增离线回归覆盖瞬时/持续探针超时、首轮及专家间漂移、有效目标字节变化、探针期间更新及固定副本稳定性；原始5项基线复现先失败，修复后定向69项通过。统筹检查format/lint/type通过（591格式文件、222源码文件），1289 contract、20 property、1 unit、2 schema及health命令通过；health保留原legacy dependency false事实。独立身份额外复核89项源码/契约检查及隔离PostgreSQL恢复/幂等/围栏2项；隔离测试不是现场交易证据。新改代码和新增证据定向secret scan无新发现；全仓仍有先前ARCH-007 JSON的既存发现，不能把全仓secret scan宣称为PASS。`make check`仅format/lint/type等前段通过，随后扫描失败；没有宣称整条命令通过。原始输出[checks-make-initial.log](checks-make-initial.log)、后续[checks-tests.log](checks-tests.log)与[统筹检查记录](coordinator-checks.json)保留。详见[测试记录](source-tests.json)、[独立源码门禁](independent-source-gate.json)、[独立PG回归](independent-pg-regression.json)。

固定runner的14角色已重新真实资格全部COMPLETED，产品仍为GPT-6.1 Sol/low、原60秒/20k预算、revision2，并通过14/14精确当前identity与真实回执重放。首轮同时开始的MainSelect及StrategyPlan候选资格都曾到60秒后TransportClosed；这两项新候选失败与09:01历史探针超时不同，已保留，随后同模型同预算有界顺序重试成功。没有伪造、删掉或改写首次失败。见[资格汇总](qualifications.json)、[候选独立复核](independent-candidate-gate.json)。开发/复核指定GPT-6.1 Sol/medium；未暴露的实际开发provider元数据为NOT_EXPOSED，产品回执模型/effort按实际保存。

统筹已备份旧配置、完成canonical暂停与guarded stop，并确认主/学习/送达三个job和旧worker退出。官方apply在原稳定account/scope下创建generation12 PAUSED_NEW_OPEN，原AG2612、一手、风险1000、DAY/NIGHT和12月1日CST截止逐项相同。全部worker缺席时仅受控安装配置/manifest/delivery plist，再依新SQL authority执行14角色连续激活至原截止；独立delta复核通过后guarded start，主PID81554，学习与送达均按新配置重载。22:38:56只读RR读回RUNNING、新鲜quote/heartbeat、账户仍暂停、stop fence清除；本阶段尚未ACTIVE或resume。见[操作独立复核](independent-operation-review.json)、[激活delta独立复核](independent-activation-delta.json)。

22:35:16暂停后安装前与22:38:56暂停启动后两个私密快照对比，旧行逐字段保留：账户现金999872.61775、已实现-105、费用22.38225、交易日11月5日一致；原2订单、2成交、3账本与零lot保持；20日报、6周报、2233 work、134渠道SENT历史回执不变。旧1502 transfer全部保留，官方generation围栏新增2项后为1504，不冒称全表数量不变。learning episode/freeze/result仍空；没有新订单、成交、Bot消息或验收collector。

新进程自然SYSTEM run `3ae4d412-7e3a-5358-8492-566ead590190` 于22:38:28创建，MainSelect/Regime/MainSynthesize分别在22:38:49、22:39:05、22:39:27记录真实provider COMPLETED，最终DEFER，没有人为制造计划；独立暂停运行态复核已给出[READY_FOR_ACTIVE_TRANSITION_AND_CANONICAL_RESUME](independent-paused-runtime.json)，主/学习/送达PID为81554/89700/89702。统筹随后完成官方g13 ACTIVE及canonical resume（22:41:35.151159 CST COMPLETED）；22:41:57只读RR读回唯一internal-main g13 ACTIVE、账户unpaused、无stop fence、主服务RUNNING及新鲜quote/heartbeat。恢复后订单/成交/lot/账本及报告/work/134渠道回执数量均保持，legacy transfer仍1504。证据位于`.runtime/arch008-repair/root-transition-g13-active.json`、`root-resume-completion.json`与`after-resume-readback.json`。最终独立复核已接受本技术修复子项，未接受ARCH-008整体现场验收。恢复后自然ACCOUNT run `123e88c3-5f58-58ce-bba0-03e91a2391b8` 于22:42:40创建；[独立恢复后读回](independent-postresume-runtime.json)在22:44:37确认g13下三个唯一新provider真实COMPLETED回执、终态DEFERRED，未复用暂停阶段回执，且无技术failure_code/research_failure_code。其FULL_PLAN_PHASE_REQUIRED/研究数据不足DEFER保留，不制造现场成交。任何一步失败保持暂停；不自动回退mutable launcher或旧Bot。技术修复验收与ARCH-008完整现场验收分开：原完整候选窗口事实保留，自然交易→复盘→实验→适用消费及必要演练仍PENDING；本修复没有补齐真实OHLCV/量/OI或假设/策略，也不把数据缺口解释成五项技术失败。
