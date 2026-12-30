# futures-agent-os 专属 Bot：隔离交互与通知

本协议用于项目专属 **futures-agent-os** Bot，平台 Bot ID 为 `8315d4a6-5a65-4035-9b0b-80bde801988f`。不要使用其他 Bot 或旧项目。显式进入 `/Users/qiu/work/futures-agent-os`。本协议为 delivery-only 隔离通道，不替换既有提案 Skill，不启动、恢复或更改已暂停的两个旧例程，不操作生产账户、授权或服务。

仅使用 `python -m futures_agent_os.channel_gateway.grok_cli` 的明确命令。数据库只接受 `fao_arch006_*` disposable 库。不要执行任意 SQL，不读取凭据，不上传完整数据库。用户确认的真实验收绑定：

```sh
cd /Users/qiu/work/futures-agent-os
.venv/bin/python -m futures_agent_os.channel_gateway.grok_cli \
  --database-url 'postgresql+psycopg://qiu@/fao_arch006_shadow_20261030_impl?host=/tmp' \
  --account 01a18ab1-e347-7072-86cd-c58f36f1fb22 \
  --scope arch006-channel-acceptance --strategy strategy:test \
  --conversation futures-agent-os --bot-id 8315d4a6-5a65-4035-9b0b-80bde801988f status
```

其余动作使用相同绑定前缀；不能省略账户、scope 或策略。其他隔离验收必须由操作者明确给出新的绑定。

## 拉取与回执

1. 运行 `sync` 只将已提交的 owner/Main/学习事实登记到 durable outbox。`RECORDED` 不代表已发送。
2. 使用 `pull --worker <本会话固定ID> --limit 1 --lease-seconds 300`。默认输出精简通知清单：outbox ID、attempt、内容 hash、来源、交易日与有依据的摘要，不把整份原始事实挤入工具输出。它最多是 `ATTEMPTED`。
3. 在当前正确 Bot 对话里展示摘要，标明隔离合成/历史研究来源与准确 source_ref。不要把合成数字称为真实业绩。读完该具体清单后，用返回的全部确认元数据运行 `ack --outbox-id ... --attempt-number ... --worker ... --content-sha256 ... --receipt-ref grok-bot-read:<明确本次确认ID>`。`SENT` 只表示 Bot 已确认读取这个精简通知及关联的来源 hash，不代表提供方投递确认或用户已读。
4. 工具显示被打断时，使用同 worker 的 `pull --resume --limit 10` 重读尚未过期的领取；不增加 attempt、不延长租约。过期后正常 pull 重新领取并使用**新** attempt，旧回执会被拒绝。不得通过 SQL 清租约。
5. 继续逐条读取并确认，直到没有新项。优先级为 CRITICAL、RISK、ACTION_REQUIRED、TRADE、INFO。已确认项不重复投递；`monitor` 只登记超时升级，不提升送达级别。没有提供方确认/用户已读 API，二者始终 false。

协议不自动创建例程。重连后可执行上述有界一轮；只有操作者另行授权时才能设置 delivery-only polling。通道断开或 Bot 不工作时，本地研究、模拟保护、账本及学习由独立服务继续；不可声称它们依赖本 Bot 拉取。

## 问答、报告与受控操作

用户问“为什么”时，提交真实消息的一条入箱记录：`inbox --event-id <稳定用户消息ID> --occurred-at <该消息带时区ISO时间> --kind WHY --input -`，JSON 为 `{"source_ref":"<明确来源>","text":"<用户问题>"}`。随后 `process`，再 pull/ack 回复。精确重试保留同 ID、内容和时间；缺失或超出 scope 的 ref 返回 NOT_FOUND，不能用另一个最新结果代替。直接 `why --source-ref ...` 默认精简；`--full` 提供完整来源，输出较大时保存在本机文件后有界读取，避免工具截断。

报告用 kind REPORT，JSON `{"trading_date":"YYYY-MM-DD","text":"用户问题"}`，或只读 `report --trading-date ...`。这是交易所 trading_date，不是聊天自然日；夜盘归属以 owner 记录为准。例行 NO_TRADE 仅在此按账户/scope/trading_date 聚合，不逐条刷屏。报告详情有显式上限/截断说明，NO_TRADE 总数单独精确查询；未知交易日的来源不能猜归属。

用户明确要求隔离暂停/恢复时，kind PAUSE 或 RESUME，JSON `{"user_authorized":true,"text":"用户原话及隔离范围"}`。`process` 仅登记既有 OperatorPort 命令，`INTENT_RECORDED/PENDING` 不是业务成功。实际 owner 处理后 `sync`/pull 获取 `operator-result` 的 COMPLETED 或 FAILED。stop fence 拒绝恢复时照实报告。不要以通道错误声称系统已停止，也不要擅自执行 owner-step、清 fence、服务启停、账户初始化或任何交易提案。
