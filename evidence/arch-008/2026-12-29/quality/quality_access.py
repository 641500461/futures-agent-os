"""Post-hoc two-way PP access, preserving common account and entry timing with no priority override."""

from __future__ import annotations

import argparse
from collections import Counter
from quality_rules import (
    HERE,
    FIRST,
    YEARS,
    BOTH,
    STARTS,
    DAYS,
    PRODUCTS,
    NAMES,
    PP,
    REFERENCE,
    PRIMARY,
    ACCESS,
    ADDITIONS,
    build,
    read,
    publish,
    require,
    src,
)
from quality_book import operate
from quality_reference import replay
from quality_eval import readback, cash_panel, evaluate_gate, sample, PRIOR, CASH
from quality_challenge import execution, describe
from quality_contrast import bounds, robust, ratio, passes, trace
from quality_stress import marked, OUT as STRESS
from quality_windows import SIZE, COUNT
from quality_timing import compare
from protect_labels import content

OUT = HERE / "access-results.json.gz"
CALENDARS = HERE / "access-execution.json.gz"
WINDOWS = HERE / "access-windows.json.gz"
NAMES_ALL = (*ACCESS["controls"], *ADDITIONS)
PAIRS = [("entry", a, b) for a, b in ACCESS["pairs"]]
FAMILY = ACCESS["sample"]["account_family"]
CONTRASTS = ACCESS["sample"]["difference_family"]
WINDOW_CASES = ("stress", "plus5_stress", "plus10_stress", "combined", "extra_tick_fixed")
require(
    len(NAMES_ALL) == 17
    and len(PAIRS) == 46
    and FAMILY == 2 * (695 + len(ADDITIONS))
    and CONTRASTS == 2 * (1117 + len(PAIRS)),
    "EXTENSION",
)


def prior_ledger(x, year, period, old, pace):
    """Reconcile the four sizing controls and reproduce all new ordinary and stressed cash tapes by enumeration."""
    original = old[str(year)]
    checked = Counter()
    for control in ACCESS["controls"]:
        require(period["scores"][control] == original["scores"][control], "DOWNSTREAM_CONTROLS")
    for name in ADDITIONS:
        if name == "incoming.one":
            require(period["scores"][name] == original["scores"]["ppOnly.one"], "ONE_EQUIVALENCE")
        for c in BOTH:
            net, orders, summary = replay(x, {y: name for y in YEARS if y >= year}, c)
            check = operate(x, name, c, year)
            require(
                net[FIRST[year] :] == period["daily"][name][c]["net"] == check.net
                and [(a.s.key, a.n, a.risk, a.held, a.pnl) for a in orders]
                == [(t.signal.key, t.quantity, t.risk, t.reserve, t.priced.net) for t in check.orders]
                and all(check.shared[k] == v for k, v in summary.items()),
                "ACCESS_REPLICA",
            )
            if name == "noPP.one":
                require(all(t.s.p != PP for t in orders), "NO_PP")
            checked.update(ledgers=1, dates=len(check.days), trades=len(orders))
        pace.pace()
    return checked


def evaluate(x, pace, check):
    refs = read(PRIOR)["accounts"]
    old = read(CASH)
    accounts = {}
    panel = {}
    differences = {}
    audit = Counter()
    intervals = {}
    for y in STARTS:
        cash, paths, changes = cash_panel(x, y, refs, pace, NAMES_ALL, PAIRS, {REFERENCE: REFERENCE})
        # Round-trip dictionary keys before comparing JSON-backed evidence.
        audit.update(prior_ledger(x, y, readback(cash), old, pace))
        panel[str(y)] = cash
        print("Access ledger", y, dict(audit), flush=True)
        intervals[y] = sample(paths, FAMILY, pace)
        contrasts = sample(changes, CONTRASTS, pace)
        for _, a, b in PAIRS:
            key = a + ">" + b
            d = differences.setdefault(key, dict(metrics=True, tail=True, interval=True, periods={}))
            for c in BOTH:
                v = cash["paired"][key][c]
                left = operate(x, a, c, y, audit=False)
                right = operate(x, b, c, y, audit=False)
                report = trace(left, right)
                require(report["delta"] == v["delta"], "ATTRIBUTION")
                joint = passes(cash["scores"][a][c], cash["scores"][b][c], ratio(left.net), ratio(right.net))
                band = contrasts[key, c]
                d["metrics"] &= joint
                d["tail"] &= v["ex3"] > 0 and v["after_year"] > 0
                d["interval"] &= robust(band)
                d["periods"][str(y) + "_" + c] = {**v, **report, "joint": joint, "bounds": band}
        print("Access intervals", y, flush=True)
    for n in NAMES_ALL:
        obj = accounts[n] = dict(
            metrics=panel["2021"]["scores"][n],
            recent=panel["2023"]["scores"][n],
            bounds={c: intervals[2021][n, c] for c in BOTH},
            recent_bounds={c: intervals[2023][n, c] for c in BOTH},
        )
        obj["gate"] = evaluate_gate(obj)
    publish(
        OUT,
        dict(
            audit=dict(audit), accounts=accounts, changes=differences, daily={y: o["daily"] for y, o in panel.items()}
        ),
        check,
    )
    print("Additional accounts, full passes", len(ADDITIONS), sum(accounts[n]["gate"]["full"] for n in ADDITIONS))


def windows(x, pace, check):
    fixed = read(STRESS)
    out = {}
    frame = []
    for n in NAMES_ALL:
        rows = out[n] = {k: [] for k in WINDOW_CASES}
        for i in range(COUNT):
            hi = i + SIZE
            for c in WINDOW_CASES[:-1]:
                b = operate(x, n, c, span=(i, hi), audit=False)
                rows[c].append(marked(b, DAYS[hi - 1]))
                if c == "stress":
                    rows["extra_tick_fixed"].append(marked(b, DAYS[hi - 1], more=1))
            if i % 36 == 0:
                pace.pace()
        for c, v in rows.items():
            if n in fixed:
                require(v == fixed[n]["values"][c], "DAILY_CONTROLS")
            for y in STARTS:
                section = v[FIRST[y] :]
                d = describe(section)
                frame.append(
                    {
                        "账户": n,
                        "最早起点": y,
                        "情景": c,
                        "总窗口": d["n"],
                        "亏损": sum(q < 0 for q in section),
                        "高于原单仓": sum(q > o for q, o in zip(section, out[REFERENCE][c][FIRST[y] :], strict=True)),
                        "最小净利元": f"{d['minimum'] / 100:.2f}",
                        "中位净利元": f"{d['median'] / 100:.2f}",
                        "最差起点": DAYS[FIRST[y] + section.index(d["minimum"])],
                    }
                )
        print("Additional windows", n, flush=True)
    publish(WINDOWS, out, check)
    publish(HERE / "access-windows.csv", content(frame), check)


def reports(x, check):
    results = read(OUT)
    accounts = results["accounts"]
    mixed = read(CALENDARS)
    windows = read(WINDOWS)
    tables = []
    details = []
    changed = {}
    for year in STARTS:
        y = str(year)
        control = mixed[y][REFERENCE]["paths"]
        for n in NAMES_ALL:
            v = accounts[n]
            a = v["metrics" if year == 2021 else "recent"]["stress"]
            runs = mixed[y][n]
            shifts = describe([b[0] - o[0] for b, o in zip(runs["paths"], control, strict=True)])
            rel = results["changes"].get(REFERENCE + ">" + n)
            item = results["changes"]["noPP.one>" + n] if n != "noPP.one" else None
            field = y + "_stress"
            suffix = [k for k in windows[n] if k != "stress"]
            tables.append(
                {
                    "起点": y,
                    "账户": n,
                    "新增研究": int(n in ADDITIONS),
                    "成交": a["trades"],
                    "手数": a["lots"],
                    "净收益元": f"{a['net'] / 100:.2f}",
                    "回撤元": f"{a['dd'] / 100:.2f}",
                    "回撤百分比": a["dd_pct"],
                    "盈利因子": a["factor"],
                    "年净变化参照": "原单仓",
                    "双起点双费用达标": rel["metrics"] if rel else None,
                    "经济筛选": v["gate"]["cost_and_tail"],
                    "完整通过": v["gate"]["full"],
                    "相对原单仓增量下界元": f"{(bounds(rel['periods'][field]['bounds'])[1] or 0) / 100:.2f}"
                    if rel and rel["periods"][field]["bounds"]
                    else None,
                    "相对去聚丙烯净变化元": f"{item['periods'][field]['delta'] / 100:.2f}" if item else None,
                    "漏单延迟高于原单仓": shifts["positive"],
                    "合计亏损超限日历数": runs["counts_tail"]["joint_paths"],
                    "亏损窗口": sum(w < 0 for w in windows[n]["stress"][FIRST[year] :]),
                    **{k + "亏损窗": sum(w < 0 for w in windows[n][k][FIRST[year] :]) for k in suffix},
                    **{
                        NAMES[p] + "净变化元": f"{item['periods'][field]['markets'].get(p, 0) / 100:.2f}"
                        if item
                        else None
                        for p in PRODUCTS
                    },
                }
            )
        for a, b in [("noPP.one", n) for n in ACCESS["controls"]] + [
            (PRIMARY, ACCESS["first"]),
            ("noPP.one", ACCESS["first"]),
        ]:
            key = a + ">" + b
            row = changed.setdefault(key, {})[y] = compare(x, x, a, key, y, None, details, b)
            require(row["total"] == results["changes"][key]["periods"][y + "_stress"]["delta"], "REPLACEMENT")
    publish(HERE / "access.csv", content(tables), check)
    publish(HERE / "access-orders.csv", content(details), check)
    publish(HERE / "access-transfers.json", changed, check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--part", choices=["all", "evaluate", "windows", "execution", "reports"], default="all")
    cli.add_argument("--check", action="store_true")
    args = cli.parse_args()
    x = build()
    pace = src.Pacer()
    if args.part in ("all", "evaluate"):
        evaluate(x, pace, args.check)
    if args.part in ("all", "windows"):
        windows(x, pace, args.check)
    if args.part in ("all", "execution"):
        execution(x, pace, args.check, NAMES_ALL, CALENDARS)
    if args.part in ("all", "reports"):
        reports(x, args.check)
