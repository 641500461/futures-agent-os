# LOCAL-002 旧工作区代码核对

按操作者要求在 `cb9e5e8` 上逐项复核两个本地备份。由当前会话直接处理，模型家族 GPT-6，具体版本和推理强度 NOT_EXPOSED，无子代理，无新增独立评审。原任务状态不变。

用 `git diff --name-only 5c0a149 ba7ce15` 和 `git diff --name-only 5c0a149 42a99f2` 可列出两批路径。后者四个文件都在前者十二个文件中，研究脚本、验证模块和研究测试内容相同，CLI 的研究命令也重合。两个备份分支还包含早期 V5 的提交历史，故只移植有效差异。

- 受限研究入口保留现行 provider、超时、输出预算和默认只生成计划的行为。补回到期、质量、用途、正整数、摘要和运行标识检查，按实际模型配置生成摘要。执行前核对签发清单，完成前检查两份研究报告。失败时记录类型，避免将异常正文写入结果。受限评估仅允许 AG/CU 双品种，兼容原测试短名。正式评估的数量要求不变。
- 飞书保留现有主对话编码，其他通知复用同一 43 字符编码。旧版的 64 字符超出[发送消息接口](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/create?lang=en-US)规定的 50 字符。持久化去重键不变。
- 保留现行飞书配置、持久化操作者命令和重启复盘。旧版本的内存会话、独立发信和监听命令及对应测试没有接入。未按旧代码增加本机凭据文件的扫描豁免。

## 验证

适配当前 CLI 默认值后，旧研究测试在原主线复现 6 项失败。以下命令在合并版本验证。全套回归使用原项目两份本机可选样本，环境变量说明见[同日测试记录](../arch-008/2026-12-22/variety-research/verification.json)。

```sh
.venv/bin/python -B -m pytest -o addopts='' -q tests/contract/test_{local_research_entry,mvp_r_validation_contracts,v3_001_gateway_contracts,local_operator_commands}.py
.venv/bin/python -B -m pytest -p no:cacheprovider -o addopts='' -q tests/contract tests/unit tests/property
.venv/bin/mypy src/futures_agent_os/channel_gateway/feishu.py src/futures_agent_os/research_experiment/mvp_validation.py
```

全套回归 3,002 项通过，其中定向 76 项也单独通过。两个源码模块类型检查通过，五个 Python 文件通过 Ruff 及密钥扫描。用模拟数据加载器和现有清单在临时目录生成两项计划并核对摘要。用模拟客户端检查飞书 SDK 构造的三次请求，重复通知的标识相同。未发送消息、调用交易模型、下单或重启服务。
