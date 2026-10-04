# futures-agent-os 模拟 Bot

专用 Bot 名称：`futures-agent-os 模拟`；标签：`新系统模拟`。2026-09-23 已在 Grok Bot 桌面应用中创建。其角色描述指定唯一仓库 `/Users/qiu/work/futures-agent-os`、本地 JSON operator CLI、研究与模拟边界；现有 `bro`、`盯盘`、`复盘` 及它们的例行任务保持独立。

操作 Skill 位于 [`skills/futures-agent-os-simulation/SKILL.md`](../skills/futures-agent-os-simulation/SKILL.md)。首次对话须明确让 Bot 在自己的本机电脑读取该文件和 [`GROK-OPERATOR.md`](./GROK-OPERATOR.md)。Bot 默认电脑可能先进入远端桌面；只有实际连接用户 Mac、执行新仓库命令并在专用 PostgreSQL 数据库留下对应命令/任务记录，才算本机接入。Bot 的文字承诺或远端桌面命令不算执行证据。

首次启动指令：

> 作为「futures-agent-os 模拟」Bot，在你的本机电脑读取 `/Users/qiu/work/futures-agent-os/skills/futures-agent-os-simulation/SKILL.md` 与 `/Users/qiu/work/futures-agent-os/docs/GROK-OPERATOR.md`。使用新仓库绝对路径和专用 `fao_grok_simulation` 数据库；查询状态与持仓，领取一项研究或复盘待办。研究判断只使用新鲜 Q4 上下文；证据不足可提交 `NO_TRADE`。查询每个修改命令的最终任务结果，列出 request ID、task ID 和事实来源。不要读取旧项目，不臆造订单、成交或收益。

`execution_authority=false` 代表真实订单路由被禁用；本地模拟资格以 `proposal_eligible`、快照时点、服务/风险门禁及最终任务结果为准。开市中断或过期快照时跳过交易判断，待新鲜行情恢复后重新领取；不复用旧快照。Bot 判断、用户反馈和系统成交事实在后续 `GROK-006` 分源关联。

## 合成复盘演练（GROK-006，仅隔离库）

`scripts/run_grok_synthetic_rehearsal.py` 只接受名为 `fao_grok_synthetic_*` 的新迁移空库，拒绝 `fao_grok_simulation`，并给数据库写入 `FAO SYNTHETIC REHEARSAL` 注释。`prepare` 用未改动的模拟服务、operator 收件箱和生产 owner 风控宪法处理固定合成夹具（`synthetic` / `memory://v1-004`，合约 `SHFE.AG2606`，2026-08-24 受控时钟），生成一笔已平仓 TradeEpisode 和一个 `TRADE_REVIEW` 待办。开仓提案由脚本提交，理由文本标明 `SYNTHETIC REHEARSAL scripted proposal (not a Bot judgment)`；系统按收件箱通道把它记为 `BOT` 来源，这不代表 Bot 做过该判断。`serve` 在该库内处理 Bot 的领取与复盘命令；`report` 只读导出事实。演练结果不计入生产业绩或真实行情现场验收。

给「futures-agent-os 模拟」Bot 的演练指令：

> 作为「futures-agent-os 模拟」Bot，本轮只做一次**合成复盘演练**，数据库固定为 `FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_grok_synthetic_rehearsal_20260924?host=/tmp'`，不要使用 `fao_grok_simulation`。在本机 `/Users/qiu/work/futures-agent-os` 按 Skill 执行：查询 `operator status`（服务显示 `STOPPED` 是预期，不做交易判断，不提交任何提案）；用 `operator tasks claim --request-id bot-synthetic-review-claim-1 --input -` 领取 `{"kind":"TRADE_REVIEW"}`，再用 `tasks status` 读取工作 ID、`fill_id`、`episode_id`；调用 `operator review context --fill-id <fill_id>`，仅在 `episode.ready=true` 时基于返回事实独立形成判断，按 `docs/GROK-OPERATOR.md` 的类型化形状用 `operator review submit --request-id bot-synthetic-review-1 --input -` 提交，`claim_request_id` 为 `bot-synthetic-review-claim-1`；在 `findings` 或 `observation` 中注明这是合成演练，开仓提案为脚本合成而非你的判断。之后查询 `tasks status` 和 `operator review context` 回读 `review` 已落盘，并列出 request ID、task ID、episode ID 与事实来源。不要修改数据库表，不要臆造事实。

## 例行任务配置（GROK-007，待现场验证）

在 Grok Bot 桌面应用中只为「futures-agent-os 模拟」新建一个例行任务，目标周期 5 分钟，交易日 08:50–15:50 与 20:50–次日 02:35（上海时间）运行（15:30 冻结日报后留出几轮处理积压复盘和日报；周六例程覆盖 10:00 策略对比）；不改 `bro`、`盯盘`、`复盘` 及其例程。2026-09-28 现场发现多条 cron 的 group 虽显示已启用，但 `automation_status=never run` 且预期 11:15/11:20 均没有签到；Bot 已将同一例程改为产品的 `Every 5 minutes`，在指令开头用上海时间检查窗口，窗外静默且不写签到。此配置仍须看到实际无人值守运行和 `routine checkin` 才算现场验收。例程指令：

> 作为「futures-agent-os 模拟」Bot，先按 Asia/Shanghai 当前时间检查工作日 08:50–15:50、工作日 20:50–次日 02:35、周六 09:50–10:20 窗口；窗外静默且不写签到。窗内在本机 `/Users/qiu/work/futures-agent-os` 按 Skill 的「例行周期」执行一轮：`operator routine next` → 按 `next_action` 领取并处理至多一项 → `operator routine checkin`。数据库固定 `fao_grok_simulation`。仅在 `notify_recommended=true` 或本轮有提交时汇报，列出 request ID、task ID 和事实来源；不读取旧项目，不重启服务。

启停入口：暂停例程在 Grok Bot 应用里关闭该例行任务；暂停新开仓用 `operator pause`；停止本机模拟进程用 `operator service stop`（须先暂停且无持仓/挂单），启动用 `operator service start`。详见 [`GROK-SIMULATION-SERVICE.md`](./GROK-SIMULATION-SERVICE.md) 运行手册。实际周期以 `routine next` 的 `cadence` 统计为准，现场验证后记录到 Evidence。

模型、推理强度、token 和费用若 Grok Bot 未显示，Evidence 记 `NOT_EXPOSED`。
