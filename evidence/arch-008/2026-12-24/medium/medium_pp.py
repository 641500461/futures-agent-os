"""Post hoc PP-only diagnostic. No selection among the results or change to the scheduled watches."""

from __future__ import annotations
from collections import Counter
import argparse
from medium_source import HERE, CASES, DAYS, YEARS, START, require, read, publish
from medium_statistics import WIDTHS, synchronized, gate
from medium_eval import Policy, run, results
from medium_data import load
from medium_overlap import SYMBOL, IDEA, STOP, PP, NEW, TARGET, LABEL, FILENAME, PERIODS, reconcile, funded
from medium_contrasts import save
from medium_labels import cny, point, SCENARIOS, REGIMES, EXITS
from medium_watch import archive_series, operate

OUT = HERE / "pp-review.json.gz"
HEADER = (
    "情景 原规则笔数 周边沿笔数 合计笔数 毛额元 手续费元 滑点元 薄量扣减元 净额元 原规则独立净额元 增量元 去三笔元 去三季元 去最佳年元 截至2025年元 最弱十二个月元 最弱起月 最弱末月 最大回撤元 亏损超限 保证金缺口 "
    + PERIODS
)
HOLD = "情景 规则 合约 方向 决策数据截至 入场交易日 入场时段 退出交易日 退出时段 平仓原因 资金起点元 风险估计元 预算元 毛额元 手续费元 滑点元 薄量扣减元 净额元 平仓后权益元 跳空"
MONTH = "情景 月份 净额元 最近十二月元"


def periods(days, changes):
    by_month = Counter()
    by_quarter = Counter()
    for day, v in zip(days, changes, strict=True):
        by_month[day[:7]] += v
        by_quarter[day[:4] + "Q" + str((int(day[5:7]) + 2) // 3)] += v
    months = list(by_month)
    dates = [int(t[:4]) * 12 + int(t[-2:]) for t in months]
    require(len(dates) >= 12 and dates == list(range(dates[0], dates[-1] + 1)), "DATE_GAP")
    windows = {months[i]: sum(by_month[d] for d in months[i - 11 : i + 1]) for i in range(11, len(months))}
    worst = min(windows, key=windows.get)
    net = sum(changes)
    require(net == by_month.total() == by_quarter.total(), "QUARTERS")
    return dict(
        monthly=dict(by_month),
        quarterly=dict(by_quarter),
        windows=len(windows),
        rolling=windows,
        worst=windows[worst],
        worst_begin=months[months.index(worst) - 11],
        worst_end=worst,
        drop_quarters=net - sum(sorted((v for v in by_quarter.values() if v > 0), reverse=True)[:3]),
    )


def save_orders(case, book):
    items = []
    cash = START
    prev = -1
    for t in book.orders:
        require(t.before == cash and prev < t.begin <= t.end and t.risk <= t.cap and t.key in (PP, NEW), "ORDER")
        v = t.priced
        gross = sum(z[0] for z in t.leg.marks)
        fee = v.fee_in + v.fee_out
        slip = v.slip_in + v.slip_out
        require(v.net == gross - fee - slip - v.penalty == sum(v.pnl) and t.begin > 0, "CASH")
        cash += v.net
        prev = t.end
        items.append(
            [
                SCENARIOS[case],
                LABEL[t.key],
                t.months[0],
                "多" if t.side > 0 else "空",
                DAYS[t.begin - 1],
                DAYS[t.begin],
                point(t.leg.start),
                DAYS[t.end],
                point(t.leg.end),
                t.leg.reason,
                *[cny(v) for v in (t.before, t.risk, t.cap, gross, fee, slip, t.priced.penalty, t.priced.net, cash)],
                t.leg.gap,
            ]
        )
    require(book.cash == cash, "LAST")
    return items


def visual_fills(ledger, data):
    labels = {**EXITS, "target": "到达目标"}
    out = []
    for t in ledger.orders:
        row = data.rows[t.begin].get(SYMBOL)
        x = t.priced
        out.append(
            [
                t.months[0],
                t.side,
                point(t.leg.start),
                point(t.leg.end),
                labels[t.leg.reason],
                REGIMES[row.state] if row else "未划分",
                t.risk,
                t.cap,
                sum(m[0] for m in t.leg.marks),
                x.fee_in + x.fee_out,
                x.slip_in + x.slip_out,
                t.begin,
                x.pnl,
                t.leg.gap,
                t.before,
                LABEL[t.key],
                "前一小时" if t.key == NEW else "原短波段",
                t.reserve,
            ]
        )
    return out


def review(check=False):
    require(
        "Post" in read(HERE / "overlap-plan.json")["context"]
        and "12644" in read(HERE / "pp-review-plan.json")["timeline"],
        "CONTEXT",
    )
    data = load()
    previous = read(FILENAME)["comparisons"]
    old, _ = archive_series()
    target = results()["primary"][TARGET]
    daily = {}
    view = dict(counts={}, series={})
    metrics = {}
    detail = {}
    ctable = []
    lines = []
    by_month = []
    for case in CASES:
        m = 15 if case == "quarter" else 5
        ledger = funded(old, data, (PP,), m, case, True, observations=view["counts"] if case == "base" else None)
        incumbent = funded(old, data, (PP,), m, case, False)
        weekly = funded(old, data, (), m, case, True)
        prior = operate(old, SYMBOL, "band", case="base" if case == "quarter" else case)
        reconcile(incumbent, prior)
        reconcile(weekly, run(data, Policy(SYMBOL, IDEA, STOP), case).account)
        require(weekly.metric["net"] == target["metrics"][case]["net"], "REFERENCE")
        a = ledger.metric
        if case in ("base", "stress"):
            for grid in ("5", "15"):
                require(a == previous[grid + "/" + case + "/pp"]["alternative"], "ALREADY_SCORED")
        metrics[case] = a
        daily[case] = ledger.net
        if case in ("base", "stress", "delay"):
            view["series"][case] = [[i, t] for i, t in enumerate(ledger.net) if t]
        if case == "base":
            view["series"]["original"] = [[i, t] for i, t in enumerate(incumbent.net) if t]
            view["series"]["fade"] = [[i, t] for i, t in enumerate(weekly.net) if t]
            view["fills"] = visual_fills(ledger, data)
        timing = periods(DAYS, ledger.net)
        detail[case] = dict(
            timing=timing,
            incumbent=incumbent.metric,
            clocks={k: sum(r.key == k for r in ledger.orders) for k in (PP, NEW)},
        )
        count = detail[case]["clocks"]
        require(sum(count.values()) == a["trades"] and timing["windows"] == 61, "INTERVAL")
        ctable.append(
            [
                SCENARIOS[case],
                count[PP],
                count[NEW],
                a["trades"],
                *[
                    cny(v)
                    for v in (
                        a["gross"],
                        a["fee"],
                        a["slip"],
                        a["penalty"],
                        a["net"],
                        incumbent.metric["net"],
                        a["net"] - incumbent.metric["net"],
                        a["ex3"],
                        timing["drop_quarters"],
                        a["net"] - max(a["annual"].values()),
                        a["net"] - a["annual"]["2026"],
                        timing["worst"],
                    )
                ],
                timing["worst_begin"],
                timing["worst_end"],
                cny(a["dd"]),
                a["breach"],
                a["margin_call"],
                *[cny(a["annual"][str(y)]) for y in YEARS],
            ]
        )
        lines.extend(save_orders(case, ledger))
        by_month.extend(
            [[SCENARIOS[case], d, cny(n), cny(timing["rolling"].get(d))] for d, n in timing["monthly"].items()]
        )
    limits = [synchronized({k: daily[k] for k in ("base", "stress")}, w) for w in WIDTHS]
    screen = gate(metrics, [v["base"] for v in limits])
    report = dict(
        metrics=metrics, details=detail, limits=limits, screen=screen, post_selection=True, eligible=False, view=view
    )
    publish(OUT, report, check)
    save("pp-review", HEADER, ctable, check)
    save("pp-ledger", HOLD, lines, check)
    save("pp-months", MONTH, by_month, check)
    print("post-selection PP only", len(ctable), len(lines), len(by_month), screen)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    review(arg.parse_args().check)
