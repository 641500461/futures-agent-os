"""Write a standalone summary from finalized private replay outputs."""

from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from html import escape
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = Path.cwd()
PORK = ROOT / ".runtime/pork-imbalance-20261201"
WORK = ROOT / ".runtime/main-candidate-fix-20261201"


def read(path):
    return json.loads(path.read_text())


def money(value):
    return f"{Decimal(value):,.2f}"


def row(*values):
    return "<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in values) + "</tr>"


def table(headings, rows):
    head = "".join(f"<th scope=col>{escape(label)}</th>" for label in headings)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table>"


def main():
    minute_path = PORK / "lh-minute-result.json"
    ablation_path = PORK / "lh-minute-ablation.json"
    frozen_path = PORK / "lh-frozen-tick-result.json"
    protected_path = PORK / "lh-protected-result.json"
    comparison_path = WORK / "comparison.json"
    inputs = [minute_path, ablation_path, frozen_path, protected_path, comparison_path]
    minute, ablation, frozen, protected, comparison = (read(path) for path in inputs)
    actual = read(HERE.parent / "quote-window-boundary/production-independent-review.json")
    that_gate = read(HERE.parent / "quote-window-boundary/replay.json")
    slot_audit = read(HERE / "schedule-slot-audit.json")
    opening = read(HERE.parent / "lh-opening-momentum/result.json")
    capacity = read(HERE / "lh-observed-path-capacity.json")
    ridge = read(HERE.parent / "lh-walk-forward-discovery/independent-review.json")
    cost_source = read(HERE / "cost-source-audit.json")
    friction_check = read(HERE.parent / "lh-friction-check/independent-review.json")
    cadence = read(HERE.parent / "lh-cadence-replay/independent-review.json")
    trigger = read(HERE.parent / "lh-cadence-replay/trigger-source-audit.json")
    horizon = read(HERE.parent / "lh-latency-compatible-horizon/independent-review.json")
    minute_rows = []
    for family, label in (("breakout", "突破追随"), ("failed_breakout", "假突破反转")):
        for period, caption in (("first", "前 22 天"), ("later", "后 22 天")):
            result = minute["runs"][f"{family}/1/{period}"]
            no_cap = ablation["results"]["unlimited_cap_same_cost"][f"{family}/{period}"]
            no_cost = ablation["results"]["unlimited_cap_no_cost"][f"{family}/{period}"]
            minute_rows.append(
                row(
                    label,
                    caption,
                    result["all"]["trades"],
                    money(result["LONG"]["net_cny"]),
                    money(result["SHORT"]["net_cny"]),
                    money(result["all"]["net_cny"]),
                    f"{no_cap['trades']} 笔 / {money(no_cap['net_cny'])}",
                    money(no_cost["net_cny"]),
                )
            )
    frozen_rows = []
    for arm, caption in (("one_observation", "单次信号"), ("two_consecutive", "连续第二次")):
        data = frozen["arms"][arm]
        remaining = int(data["unclosed"] is not None)
        closed = data["counts"]["accepted_entries"] - remaining
        frozen_rows.append(
            row(
                caption,
                closed,
                remaining,
                data["performance"]["1"]["wins"],
                money(data["performance"]["1"]["realized_cny"]),
                money(data["performance"]["2"]["realized_cny"]),
            )
        )
    protected_rows = []
    for period, caption in (("first", "前 7 天"), ("later", "后 7 天（单边行情未能平仓，提前停算）")):
        for arm, label in (("follow", "顺盘口方向"), ("fade", "逆盘口方向")):
            for slip in (0, 1):
                data = protected["results"][f"{period}/{arm}/{slip}"]
                protected_rows.append(
                    row(
                        caption,
                        label,
                        slip,
                        data["closed"],
                        data["skipped"].get("unresolved_position", 0),
                        money(data["all"]["realized_cny"]),
                    )
                )
    paired = [item for item in comparison if item["status"] == "COMPLETED"]
    review_budget_path = HERE / "review-budget-production.json"
    review_budget = read(review_budget_path) if review_budget_path.exists() else None
    budget_update = ""
    if review_budget:
        resumed = datetime.fromisoformat(review_budget["local_resume_at"]).strftime("%H:%M:%S")
        budget_update = (
            f"<p>北京时间 {resumed} 已上线审查时间修复。为 Main 汇总预留计算时间，"
            "完整计划的有效期仍以行情快照后五分钟和当时交易时段结束两者中较早者为准。"
            '<a href="review-budget-production.json">现场核验</a></p>'
        )
    research_table = table(
        ("形态", "时间段", "笔数", "多头净额", "空头净额", "净额", "去掉风险上限", "再去掉交易成本"), minute_rows
    )
    old_book_table = table(
        ("原规则信号", "已平仓", "未平仓", "已平仓盈利笔数", "原手续费净额", "双倍手续费净额"), frozen_rows
    )
    new_book_table = table(("时间段", "方向", "每边额外滑点（跳）", "已平仓", "未平仓", "已实现净额"), protected_rows)
    report = f"""<!doctype html><html lang=zh-CN><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1"><title>生猪 2701 为什么没有模拟挂单</title>
<style>
body{{font:16px/1.6 system-ui,sans-serif;margin:0;background:#f1f5f4;color:#152b2b}}
main{{max-width:1040px;margin:auto;padding:38px 20px 64px}}section{{background:#fff;margin:20px 0;padding:20px 24px;border-radius:12px}}
h1,h2{{line-height:1.25}}h1{{font-size:clamp(26px,5vw,40px)}}h2{{font-size:24px;margin-top:0}}
.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}
th,td{{padding:9px 12px;border-bottom:1px solid #d8e3e0;text-align:left;white-space:nowrap}}
thead{{background:#e5f0ed}}small{{color:#3f5b59}}a{{color:#086257}}details{{margin-top:18px}}
</style><main><h1>生猪 2701 为什么没有模拟挂单</h1>
<p>12 月 1 日核查。生猪有 {slot_audit["full_sample"]["terminal_rows"]} 条定时终态记录，重合的调度时间合并后有 {slot_audit["full_sample"]["distinct_due_slots"]} 个时点。11 月 12 日旧日历标识反复建任务，多记了 460 条。之后仍有 {slot_audit["after_2026_11_12"]["distinct_due_slots"]} 个时点，其中 {slot_audit["after_2026_11_12"]["slots_with_completed_select"]} 个有 Main 初筛完成回执。送审意图和模拟订单均为 0。<a href="schedule-slot-audit.json">原始记录核对</a></p>
<section><h2>实际修复</h2><p>北京时间 18:01:53，Main 恢复运行，已修正报价恰好跨分钟时对仍然新鲜的合格相邻样本的误拒。</p>
<p>同一 58 轮回放恢复 2 轮输入，质检要求仍含两个样本及原新鲜度；安装 97 项测试通过，独立复核了真实状态、两个调度线程、空仓及零挂单。当前现场证据是闭市控制恢复。</p>
{budget_update}
<p><a href="../quote-window-boundary/production-independent-review.json">现场独立复核</a> · <a href="../candidate-replay/report.html">58 轮逐轮诊断</a></p></section>
<section><h2>突破与反转，成本和门槛分别影响多少</h2>
<p>9 月 23 日至 12 月 1 日的 44 个完整已观察交易日，9,900 根分钟线。规则按前 30 分钟高低点找突破或失败反转，下一分钟入场，止损在结构外，最多持有 20 分钟。在同根 K 线同时碰到止损和目标时先计止损。</p>
<p>表中净额均为元。主对照计当前治理手续费、每边一跳用于模拟买卖价差、每边一跳额外滑点。一手初始估计亏损上限 1,000 元。右两列为离线反事实，移除上限后交易更多，两段也都亏损。下一分钟成交及价差属于历史研究假设。</p>
<div class=scroll>{research_table}</div>
<details><summary>看两个有利的样本</summary><p>10 月 28 日 14:05 做空，回放从 9885 开到 9835 平，扣费后 +736.90 元。11 月 17 日 11:10 做多，回放从 9720 开到 9750 平，扣费后 +417.70 元。两笔都是历史分钟线模拟，包含本表成本假设。</p></details>
<p><a href="lh-minute-protocol.json">筛查规则</a> · <a href="lh-minute-independent-review.json">逐笔独立复算</a> · <a href="lh-minute-calendar.json">实际交易日核验</a></p></section>
<section><h2>尾盘动量与观望后实际行情</h2>
<p>固定以 09:00–09:30 涨跌方向做尾盘信号，比较 14:31 和 14:35 入场。44 天分钟线的前后半段都亏损；用实际买卖一档重放 14 天，四组对照中只有较晚入场的后一段为正，未达到继续前向验证门槛。<a href="../lh-opening-momentum/report.md">尾盘对照与原假设</a></p>
<p>从最近 17 轮行情合格但观望的样本出发，使用流程结束后的真实买卖一档，14 轮可以在同一时段回放到止损或十分钟结束。计入买卖价差、手续费和进出各一跳滑点，且以估计初始亏损 1,000 元为止损上限。在止损触发或十分钟内曾出现正净额的路径有做多 5 轮、做空 8 轮；固定止损或到时退出后，正净额分别为 1 和 6 轮。最佳价标记和方向均是事后对照。<a href="lh-observed-path-capacity.json">逐轮价格路径</a></p></section>
<section><h2>先前行情能否选出值得下单的多空方向</h2>
<p>用 6 月至 9 月的 81 个交易日拟合净额，只用该时点之前同一连续盘里已结束的分钟线。把模型固定后，在 9 月至 12 月的 44 个交易日检验，每轮预留三分钟审查，入场后最多持有十分钟。假设已计一手结构止损、手续费和滑点。</p>
<p>后段 {ridge["evaluation_decisions_recomputed"]} 个时点中，多空最高预测净额分别为 {money(ridge["max_later_predicted_net_cny"][0])} 元和 {money(ridge["max_later_predicted_net_cny"][1])} 元。模型没有可进入前向验证的信号，未安装。<a href="../lh-walk-forward-discovery/report.md">早期训练和后段检验</a> · <a href="../lh-walk-forward-discovery/independent-review.json">独立复算</a></p></section>
<section><h2>额外滑点是否挡掉候选</h2>
<p>本机模拟器以成交时盘口作基准，额外平移为零。订单实际到达时买卖一档仍可能变化。保持同一批历史价格、进出场时间及止损不变，14 条做空路径按买卖一档和手续费合计 {money(cost_source["fixed_paths"]["SHORT"]["baseline_net_cny"])} 元，进出各加一跳后为 {money(cost_source["fixed_paths"]["SHORT"]["stress_net_cny"])} 元。这批路径在两个交易日内重叠，不能当作可独立下单的策略收益。</p>
<p>保持相同的方向模型和止损规则，用较低成本重新训练，后段 616 个时点仍无正预测。乐观到只算手续费时，唯一的正预测是 10 月 27 日 09:30 做空，预测约 +23.53 元，一手估计止损损失约 1,502.27 元，超过原 1,000 元研究风险限额。实际盘口对照没有收到合格候选，策略未安装。<a href="cost-source-audit.json">同场景成本核对</a> · <a href="../lh-friction-check/report.md">不同成本重训</a> · <a href="../lh-friction-check/independent-review.json">独立复算</a></p></section>
<section><h2>扫描间隔和信号有效期</h2>
<p>空仓时，Main 会收到内存行情。当前用于唤起模型的价格事件来自成交模拟器记录，行情进来时已有持仓或待处理订单才走这条写入路径。历史两合约范围内没有该类交易消费事件，正常分析依交易时段每十分钟调度。<a href="../lh-cadence-replay/trigger-source-audit.json">生产接线和历史记录核对</a></p>
<p>14 天逐笔行情中，固定旧盘口规则出现 {cadence["occurrences"]} 次信号，十分钟网格只碰到 {cadence["phase_10minute_captures"]} 次。规则原入场期限为 30 秒。已完成初筛的 21 轮生猪历史任务，走到终态的中位耗时约 {trigger["archive_completed_select_times"]["DCE.LH2701"]["median_terminal_sec"]:.1f} 秒。若等三分钟再重查，{cadence["approval_statuses"]["main_3m_renewed_diagnostic"]["READY"]} 个新时点满足盘口约束，{cadence["approval_statuses"]["main_3m_renewed_diagnostic"]["CONDITION_LOST_AT_APPROVAL"]} 次原方向条件已失效。逐分钟扫描看见更多触发，固定跟随规则仍亏。<a href="../lh-cadence-replay/report.md">同一盘口规则的频率与延迟对照</a></p>
<p>另用同一信号输入和三分钟等待条件，对比持有 10 分钟与 30 分钟。后 44 天里共享的 {horizon["common_evaluation_slots"]} 个时点，两套模型都无正预测。此条件没有进入逐笔或现场验证。<a href="../lh-latency-compatible-horizon/independent-review.json">同场景持有期复算</a></p></section>
<section><h2>逐笔重放旧盘口规则</h2>
<p>11 月 12 日至 12 月 1 日，从天勤历史逐笔回放读取 327,323 个事件，使用 {frozen["source_rows_used"]:,} 个符合双边条件的观察。旧规则用 20% 挂量差、两跳止损，没有止盈或到时退出。已平仓的交易都由止损退出，单次与连续两次各留出真实的方向信号。</p>
<div class=scroll>{old_book_table}</div>
<p>这是 14 天生猪单合约诊断。原登记的联合实验要求至少 20 个完整交易日和铁矿石，原样本及要求继续保留。此表用历史事件时间、真实可见的买卖一档及模型可成交深度，金额为假设成交的已实现净额。</p></section>
<section><h2>补上止盈与到时退出后</h2>
<p>研究组固定四跳止损、八跳止盈、十分钟到时退出，两组分别顺和逆盘口。11 月 23 日 14:41 后出现单边盘口，买一为 10060，缺卖一。空头缺买回价格；多头虽有卖出价，本次对照要求双边报价才推进，仍保留未平仓。</p>
<div class=scroll>{new_book_table}</div>
<p>两组都没有达到后续验证门槛，未启用。后半段的未平仓路径不能按完整后七天盈利或亏损解读。<a href="lh-protected-imbalance-protocol.json">新规则</a> · <a href="lh-tick-independent-review.json">逐笔独立复核</a></p></section>
<section><h2>Main 的模型判断</h2>
<p>相同冻结输入的 11 次对照中，{len(paired)} 次完成并仍选择不交易，{len(comparison) - len(paired)} 次本地超时。提示实验没有产出方向、价格和保护齐备的可送审方案。</p>
<p>原始 58 轮中，2 次汇总调用只分得 27 秒和 31 秒并到时退出。同样的两份输入、同一模型提高到 45 秒后，都在约 29 秒完成，结果分别是不交易和暂缓。用实际角色耗时重放，完整审查的中位耗时组合约 120 秒，超过原 115 秒。<a href="graph-wall-replay.json">耗时重放</a> · <a href="synthesis-timer-trial.json">同输入复跑</a></p>
<p><small>研究和模拟用途。来源为项目归档、天勤 TqSdk 同合约分钟线及逐笔历史回放，金额使用当前治理手续费作为历史成本假设。<a href="https://doc.shinnytech.com/tqsdk/latest/reference/tqsdk.backtest.html">天勤历史回放接口</a></small></p></section>
</main></html>"""
    (HERE / "report.html").write_text(report)
    summary = {
        "status": "QUOTE_WINDOW_FIX_DEPLOYED_RESEARCH_NO_ELIGIBLE_STRATEGY",
        "arch_008_status": "IN_PROGRESS",
        "input_sha256": {str(path.relative_to(ROOT)): sha256(path.read_bytes()).hexdigest() for path in inputs},
        "production": {
            key: actual[key]
            for key in (
                "status",
                "pid",
                "observed_at",
                "producer",
                "flat",
                "working_orders",
                "execution_readiness",
                "profile_objects_and_qualifications_identical",
                "permitted_installed_diff",
            )
        },
        "gate_replay": {key: that_gate[key] for key in ("counts", "historical_quote_projection")},
        "slot_audit": {key: slot_audit[key] for key in ("full_sample", "after_2026_11_12")},
        "opening_momentum": {
            key: value["summary"] for key, value in opening["arms"].items() if key.endswith("/momentum")
        },
        "actual_price_path_room": capacity["summary"],
        "earlier_only_directional_model": ridge,
        "book_friction_audit": {"fixed_paths": cost_source["fixed_paths"], "research": friction_check},
        "trigger_and_latency": {
            "cadence": cadence,
            "archive_timing": trigger["archive_completed_select_times"],
            "horizon": horizon,
        },
        "minute_results": {key: value for key, value in minute.items() if key != "trades"},
        "minute_ablation": ablation,
        "frozen_tick_results": {
            **frozen,
            "arms": {
                name: {key: value for key, value in arm.items() if key != "trades"}
                for name, arm in frozen["arms"].items()
            },
        },
        "protected_tick_results": {
            **protected,
            "results": {
                name: {key: value for key, value in arm.items() if key != "trades"}
                for name, arm in protected["results"].items()
            },
        },
        "model_comparison": {
            "calls": len(comparison),
            "completed_no_trade": sum(x["after"] == "NO_TRADE" for x in paired),
            "failed": len(comparison) - len(paired),
            "model": "gpt-6.2-sol",
            "effort": "low",
            "candidate_revision_deployed": False,
        },
    }
    if review_budget:
        summary["review_budget_production"] = review_budget
    (HERE / "result-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
