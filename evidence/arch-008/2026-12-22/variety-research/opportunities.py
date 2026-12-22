"""Trace selected signals into new positions and completed trades. Read-only, no reselection."""

from __future__ import annotations

from collections import Counter
from itertools import groupby

from intervals import CROSS
from pack import read_package, unpack
from replay import replay, ledger
from reporting import NAMES, TITLES, money, table
from screening import read, report_path, metrics
from signals import BOOK
from sources import PRODUCTS, require


def trace_signals(p, receipt, code, expected=None):
    require(receipt["signals"] == [code], "ONE_LOCKED_POLICY")
    rule = BOOK[code]
    panel, tape, available = unpack(p, receipt)
    signs = tuple(tape[code])
    path = replay(p, rule.horizon, panel, signs)
    account = ledger(path)
    m = account.metrics
    require(expected is None or expected == m, "CHANGED_RESULT")
    n = len(panel) - int(rule.horizon in CROSS)
    ready = sum(available[rule.key][:n])
    targets = sum(bool(s) for s in signs[:n])
    require(0 <= targets <= ready <= n, "SOURCE_COUNTS")
    out = dict(
        days=n,
        ready=ready,
        no_signal=ready - targets,
        signals=targets,
        last=m["signals"] - targets,
        valid=m["valid"],
        invalid=m["invalid"],
    )
    if not m["valid"]:
        return out
    starts = {step.i for step in path.steps if step.enter}
    continuations = sum(not step.enter for step in path.steps)
    unfilled = path.issues["unfilled"]
    budget = path.issues["budget"]
    require(len(starts) == len(account.deals) == m["trades"], "ENTRIES_DISAGREE")
    require(len(starts) + continuations + unfilled + budget == targets, "UNEXPLAINED_SIGNAL")
    require(
        sum(x["length"] for x in account.deals) == len(starts) + continuations,
        "UNEXPLAINED_HOLDING",
    )
    longest = max((len(list(g)) for opened, g in groupby(range(n), starts.__contains__) if not opened), default=0)
    gross_wins = sum(t["gross"] > 0 for t in account.deals)
    fee_wins = sum(t["gross"] > t["fees"] for t in account.deals)
    require(gross_wins >= fee_wins >= m["win"], "COST_INCREASED_WINS")
    out.update(
        entries=len(starts),
        carried=continuations,
        unfilled=unfilled,
        budget=budget,
        longest=longest,
        gross_wins=gross_wins,
        fee_wins=fee_wins,
        net_wins=m["win"],
        fees_lost=gross_wins - fee_wins,
        slip_lost=fee_wins - m["win"],
        gross=m["gross"],
        fees=m["fees"],
        slip=m["slip"],
        net=m["net"],
    )
    return out


def section(stage):
    selected = read(report_path("check"))["items"]
    items = read_package(stage)["receipts"]
    locked = metrics(stage)
    counts = Counter()
    rows, costs, errors = [], [], []
    for p in PRODUCTS:
        code = selected[p]["choice"]
        r = trace_signals(p, items[p], code, locked[p][code]["base"])
        row = [NAMES[p], BOOK[code].title, r["days"], r["ready"], r["no_signal"], r["signals"]]
        if not r["valid"]:
            rows.append(row + ["中断"] * 5)
            errors.append(f"{NAMES[p]} 在 {r['invalid']} 中断，未纳入合计。")
            continue
        counts.update({k: v for k, v in r.items() if type(v) is int})
        rows.append(row + [r[k] for k in ("carried", "unfilled", "budget", "entries", "longest")])
        means = [money(r[k] / r["entries"]) if r["entries"] else "—" for k in ("gross", "fees", "slip", "net")]
        costs.append([NAMES[p], r["entries"], r["gross_wins"], r["fees_lost"], r["slip_lost"], r["net_wins"], *means])
    if not costs:
        return [f"## {TITLES[stage]}", *errors]
    return [
        f"## {TITLES[stage]}",
        f"完整的 {len(costs)} 个品种共 {counts['signals']:,} 次方向信号，"
        f"{counts['carried']:,} 次延续同一持仓，{counts['unfilled']} 次入场分钟无成交，"
        f"{counts['budget']} 次因日内止损预算放弃，得到 {counts['entries']:,} 笔完整交易。"
        f"另有 {counts['last']} 次期末跨日信号缺少下一交易日，不参与回放。",
        table(
            [
                "品种",
                "已定规则",
                "可回放日",
                "有资料",
                "未触发",
                "信号",
                "续持",
                "无成交价",
                "预算不足",
                "开仓",
                "最长未新开日数",
            ],
            rows,
        ),
        *errors,
        f"在这些完整交易中，{counts['gross_wins']:,} 笔毛利为正。先扣手续费后有 {counts['fees_lost']} 笔失去盈利，"
        f"再扣滑点后又少 {counts['slip_lost']} 笔，保留 {counts['net_wins']:,} 笔盈利。"
        "表中均值以各品种全部完整交易为分母，单位为元，分项独立四舍五入。",
        table(
            [
                "品种",
                "笔数",
                "毛利正",
                "手续费抵消",
                "滑点抵消",
                "净利正",
                "笔均毛利",
                "笔均手续费",
                "笔均滑点",
                "笔均净额",
            ],
            costs,
        ),
    ]


def document():
    lines = [
        "# 从方向信号到完整交易",
        "只追踪 2024 年后锁定的十个研究对象，包括未通过前两段的诊断对象。"
        "按主情景每手计算，按品种统计次数，不合并资金。此处没有调用模型或下单。"
        "关于在用模拟为何很少进入评审与执行，另见[原系统逐轮排查](../fill-diagnosis/report.md)。",
        "可回放日按各品种交易日计，隔夜和跨日扣去最后一天。有资料指高周期及对应决策窗口均可用，"
        "未触发指有这些资料但规则没有给出方向。信号数等于续持、无成交价、预算不足与开仓之和。"
        "最长未新开日数含续持日、资料不足的交易日及首尾区间。预算不足只计日内规则无法预留至少三跳止损，"
        "其他规则的额外预算检查见[跨日复核](audit.md)。",
        *section("test"),
        *section("seen"),
        "## 口径边界",
        "分钟有成交只能支持模拟的首笔价格假设，不能证明当时买卖报价、排队顺序与可成交量。"
        "手续费和滑点按上述顺序归因，只比较同一批交易的损益，未改动开平时点。"
        "单笔由盈转亏的数量无法说明总净额，须与[分品种回撤及分期表现](report.md)一起看。",
    ]
    return "\n\n".join(lines) + "\n"
