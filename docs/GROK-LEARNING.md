# GROK-006 复盘与实验操作说明

状态：GROK-006 已于 2026-10-12 完成真实 Bot 模拟开平仓、持久复盘与假设实验验收；Evidence 见 ROADMAP 最新完成记录。当前服务要求数据库迁移到 `0026_grok_007_stop_fence`；提案谱系数据结构始于 `0025_grok_006_strategy_lineage`，验证与升级建议的数据结构始于 `0019_grok_006_research_baseline`。

## 复盘来源

`fao.grok_learning_episode` 由同一模拟交易的入场成交、退出成交、原决策和账本事实投影生成。`grok_learning_source_fact` 逐条标注 `SYSTEM`、`BOT` 或 `USER`；Bot 复盘和用户反馈各自追加，不改写订单、成交或账本。缺少必要事件的交易保持待复盘状态。

经验候选仅为 `CANDIDATE`，数据库约束 `activation_allowed=false`。研究结果、Bot 判断和用户反馈不能自动启用经验或策略版本；策略晋升仍使用既有人工批准与独立激活门禁。

## 受治理历史实验

本机离线入口 `scripts/run_grok_learning_experiment.py` 只读取 `V5-012` 当前准许的 SHFE 官方日线研究数据。它核对部署清单中的数据集 ID、内容哈希、品种、记录数和复审有效期，然后用受限研究 suite 完成点时回放、L0/L1、walk-forward、成本压力和反事实测试。数据为 `Q2_RESEARCH`，仅可做回顾性研究；实验不会进入模拟撮合，也不会生成订单。

在仓库根目录运行：

```sh
uv run python scripts/run_grok_learning_experiment.py \
  --episode-id r003-ag-uptrend \
  --output evidence/grok-006/official-shfe-experiment-2026-09-23.json \
  --database-url "$FAO_DATABASE_URL"
```

结果按内容哈希幂等存入 `fao.grok_learning_experiment`，同时把实验中的假设与可执行计划注册为研究基线 `strategy-version://<sha256>`。基线状态固定为 `REGISTERED_RESEARCH_ONLY`、`activation_allowed=false`，不构成治理审批或策略启用。只有完整实验可存入，修改同一哈希的内容会被拒绝。使用 `--candidate-id lesson_candidate_<uuid>` 关联经验时，候选的 `validation_plan` 必须是 `grok-learning-validation-binding.v1` JSON 字符串，逐项声明 `research_episode_id`、`dataset_manifest_sha256`、`hypothesis_ref`、`hypothesis_sha256`、`plan_ref`、`primary_metric` 和 `cost_assumption_ref`；这些值须与实验 artifact 的假设、计划、结果和裁决链一致。同品种而假设或数据集不同的实验拒绝关联。关联不改变候选状态。一次实验的 `REJECT` 结论应保留，不能转写成验证通过。

## 候选验证与升级建议

实验关联后，用 `operator lessons validate` 提交 `{"candidate_id":"lesson_candidate_…","experiment_sha256":"<64位摘要>"}`；读取返回的 `operator_task` 状态。确定性验证核对候选计划绑定、实验完整性、五类工具、样本外正收益 fold 比例、成本压力收益和样本外日收盘代理回撤，并保存 `PASS`、`REJECT` 或 `DEFER` 与来源引用。当前固定验证门槛为样本外正收益 fold 比例至少 `0.5`、成本压力净收益大于 `0`、`oos_daily_close_proxy_max_drawdown_ratio` 不超过 `0.2`。此回撤指标使用点时封存的样本外测试日条，逐日累加信号方向的下一收盘收益并扣除预设单次信号成本，再计算代理净值的峰谷比例；指标必须同时声明 `ratio` 单位和 `additive_oos_daily_close_net_return.v1` 方法。它是日收盘研究代理，不是盘中盯市、实际成交或账户权益最大回撤。当前只有 `FOLLOW` 假设可获得 `PASS`；`INVERT` 的原始工具指标尚未转换为假设方向，故保持 `DEFER`。缺失或不合规的代理回撤指标也为 `DEFER`，已明确失败的样本外/成本指标或实验 `REJECT` 保留为 `REJECT`。验证使用 `LessonValidationService.assess` 记录结论，不创建活动 `ValidatedLesson`。

Bot 可用 `operator lessons propose-upgrade` 提交仅供审查的建议，字段为 `candidate_id`、`validation_id`、`recommendation`、`baseline_strategy_ref`、`config_changes`、`rationale`。`PROPOSE_VERSION` 仅接受可重放的 `PASS` 验证、与该验证实验精确绑定的已注册研究基线，以及声明式参数变化；仅有符合格式的基线字符串不足以通过。`RESEARCH_MORE` 对 `REJECT`/`DEFER` 使用空变化。建议始终为 `PROPOSED`、`activation_allowed=false`，不会写活动策略版本、订单或启用状态。后续策略晋升须独立完成离线证据、用户批准、治理注册和激活。

本次实测 40 条 `SHFE.AG.DOMINANT_OI` 历史记录，五项工具均成功，但信号准确率 `0.44736842` 低于反向对照 `0.55263158`，样本外正收益 fold 比例 `0.33333333`；确定性裁决为 `REJECT`。数据是已获取的历史日线，不能充当 Grok Bot 的实时盘口判断或现场模拟成交证据。
