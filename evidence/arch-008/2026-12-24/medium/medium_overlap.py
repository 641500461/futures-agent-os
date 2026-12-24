"""Post-selection stress check. Does the weekly PP candidate add independent funded exposures?"""

from __future__ import annotations
import argparse
from collections import Counter
from statistics import correlation
from types import SimpleNamespace
from medium_source import HERE, PRODUCTS, YEARS, DAYS, WEEK, START, week, require, read, publish, costs, limit, variant
from medium_book import Policy, run, Result
from medium_eval import results
from medium_data import Universe, load
from medium_labels import cny, point, SCENARIOS
from medium_contrasts import save
from medium_statistics import WIDTHS, synchronized
from medium_watch import PP, CORN, FUEL, COMMON, PREVIOUS, MOVES, archive_series, retry
from watch_capacity import select as admission, path_for, finer, book, tariff
from cashbook import price, Account, Record, operate, path_key

TARGET = read(HERE / "overlap-plan.json")["target"]
SYMBOL, IDEA, STOP = TARGET.split("/")
NEW = "PP_weekly"
FILENAME = HERE / "overlap.json.gz"
LABEL = {PP: "聚丙烯原回摆", CORN: "玉米", FUEL: "燃料油与聚丙烯", NEW: "聚丙烯周边沿"}
ACCOUNTS = {"pp": (PP,), "three": (PP, CORN, FUEL)}
SETS = {"pp": "仅原聚丙烯", "three": "原三条"}
require((SYMBOL, IDEA, STOP) == (PRODUCTS[0], "fade", "hour"), "CHECKED_ONLY")
PERIODS = " ".join(str(y) + "元" for y in YEARS)
TIMING = "周内第几日 情景 候选 笔数 毛额元 费用和滑点元 净额元 去三笔元 回撤元 超限 " + PERIODS
CHANGE = (
    "原账户 撮合分钟 情景 原笔数 新笔数 新周边沿笔数 新周边沿净额元 失去原笔数 失去原净额元 恢复原笔数 恢复原净额元 原净额元 新净额元 净增量元 原去三笔元 新去三笔元 原回撤元 新回撤元 原超限 新超限 去三笔周边沿后增量元 去最佳年增量元 最低单项下界元 最低校正下界元 "
    + PERIODS
)
DRILL = (
    "原账户 撮合分钟 情景 变化 规则 合约与方向 入场交易日 退出交易日 参考入场时间 参考退出时间 单笔净额元 对差额贡献元"
)


def ordinal(dates):
    counts = Counter()
    out = []
    for day in dates:
        w = week(day)
        counts[w] += 1
        out.append(counts[w])
    return out


def classify_overlap(item, others):
    same = opposite = starts = False
    days = set()
    for r in others:
        lo = max(item.begin, r.begin)
        hi = min(item.end, r.end)
        if lo > hi:
            continue
        days.update(range(lo, hi + 1))
        starts |= item.begin == r.begin
        # Standalone records carry short keys, shared ledgers use fully qualified names.
        if SYMBOL in r.products:
            position = r.side * (1 - 2 * r.products.index(SYMBOL))
            same |= position == item.side
            opposite |= position != item.side
    return bool(days), starts, same, opposite, len(days)


def compare_exposure(weekly, other):
    count = Counter()
    cash = Counter()
    for t in weekly.account.orders:
        clash, opened, same, opposite, n = classify_overlap(t, other.orders)
        count.update(overlap=int(clash), entered=int(opened), same=int(same), opposite=int(opposite), days=n)
        cash["touched" if clash else "separate"] += t.priced.net
    require(cash.total() == weekly.metric["net"] and count["days"] <= weekly.metric["exposed"], "OVERLAP")
    if all(SYMBOL in r.products for r in other.orders):
        require(count["overlap"] <= count["same"] + count["opposite"], "DIRECTION")
    return dict(
        count=dict(count),
        cash=dict(cash),
        correlation=round(correlation(weekly.account.net, other.net), 8),
        compare_trades=len(other.orders),
        compare_net=sum(other.net),
    )


def timing(data, target):
    ords = ordinal(DAYS)
    require(max(ords) == 5 and tuple(k == 1 for k in ords) == WEEK, "EXCHANGE_WEEK")
    profiles = {}
    records = []
    for n in range(6):
        group = Universe(data.years, [r if not n or j == n else {} for j, r in zip(ords, data.rows, strict=True)])
        for case in MOVES:
            result = run(group, Policy(SYMBOL, IDEA, STOP, daily=True), case)
            m = result.metric
            if n < 2:
                expected = target["metrics"][case] if n else target["controls"]["daily"][case]
                require(all(m[q] == expected[q] for q in m if q != "stages"), "TIME_ANCHOR")
            profiles[str(n) + "/" + case] = m
            records.append(
                [
                    n or "全部",
                    SCENARIOS[case],
                    m["stages"].get("signals", 0),
                    m["trades"],
                    cny(m["gross"]),
                    cny(m["fee"] + m["slip"]),
                    cny(m["net"]),
                    cny(m["ex3"]),
                    cny(m["dd"]),
                    m["breach"],
                    *[cny(m["annual"][str(y)]) for y in YEARS],
                ]
            )
    return profiles, records


def candidate(row):
    if not row:
        return None
    sign, fast = row.votes[IDEA]
    if not sign:
        return None
    require(fast and sign in (1, -1), "FADE")
    risk, reserve = row.checks[0]
    return dict(side=sign, risk=risk, reserve=reserve, products=[SYMBOL], months=[row.symbol])


def variant_offer(code, entry, case):
    if case != "reverse":
        return entry
    require(code in (PP, NEW), "REVERSE_SCOPE")
    result = {**entry, "side": -entry["side"]}
    if code == PP:
        result.update(risk=entry["reverse_risk"], reserve=entry["reverse_reserve"])
    return result


def path_at(i, row, side, minutes, case="base"):
    require(minutes == 5 or (minutes == 15 and case in ("base", "stress", "quarter")), "PP_CLOCK")
    key = "h" + ("+" if side > 0 else "-") + variant("quarter" if minutes == 15 else case, True)
    rec = row.paths[key]
    if isinstance(rec, str):
        return rec
    z = Result(*rec)
    return dict(
        start=z.start_minute,
        end=z.end_minute,
        through=DAYS[i + len(z.marks) - 1],
        marks=[[v] for v in z.marks],
        costs=[[z.opening, z.closing, z.opening2, z.closing2, z.in_tick, z.out_tick, costs(SYMBOL)[2]]],
        margin=z.margin,
        gap=z.gap,
        tie=z.tie,
        thin=z.thin,
        reason=z.reason,
        worst=z.worst,
    )


def funded(rows, data, choices, minutes, case, append, *, observations=None):
    """Do not attempt to fill the new signal if a pre-existing signal used up the date."""
    require(case in MOVES or set(choices) <= {PP}, "CANDIDATE_SCOPE")
    a = Account(list(DAYS), [0] * len(DAYS))
    count = Counter()
    occupied = -1
    for i, (old, group) in enumerate(zip(rows, data.rows, strict=True)):
        require(DAYS[i] == old["day"], "ORDER")
        options = []
        for code in choices:
            p, k = code.split("/")
            item = old["events"].get(p, {}).get(k)
            if item:
                options.append((code, variant_offer(code, item, case)))
        if append and WEEK[i] and (event := candidate(group.get(SYMBOL))):
            options.append((NEW, variant_offer(NEW, event, case)))
        count["signals"] += len(options)
        if i <= occupied:
            count["held"] += len(options)
            a.stages["occupied"] += 1
            continue
        selected = admission(options, a.cash, count)
        if not selected:
            a.stages["idle"] += 1
            continue
        code, entry = selected
        side = entry["side"]
        if code == NEW:
            path = path_at(i, group[SYMBOL], side, minutes, case)
        elif code == PP:
            path = entry["paths"][path_key("base" if case == "quarter" else case)]
        else:
            path, _ = path_for(code, entry, True)
        if isinstance(path, str):
            require(path in ("empty", "band"), "EXHAUSTED")
            count[path] += 1
            a.stages[path] += 1
            continue
        leg = SimpleNamespace(**path)
        debit = price(leg, case if case != "quarter" else "base")
        occupied = i + len(debit.pnl) - 1
        require(DAYS[occupied] == leg.through and DAYS[i][:4] == DAYS[occupied][:4], "HORIZON")
        require(not a.orders or a.orders[-1].leg.end < leg.start, "BUSY")
        cols = tuple(entry["products"])
        require(
            len(cols) == 1 + int(code == FUEL) == len(leg.costs) and all(len(v) == len(cols) for v in leg.marks), "LEG"
        )
        for j, p in enumerate(cols):
            tariff(p, DAYS[i], DAYS[occupied], side * (1 - 2 * j), sum(m[j] for m in leg.marks), leg.costs[j])
        a.net[i : occupied + 1] = debit.pnl
        a.orders.append(
            Record(
                code,
                side,
                cols,
                tuple(entry["months"]),
                i,
                occupied,
                a.cash,
                limit(a.cash),
                entry["risk"],
                entry["reserve"],
                leg,
                debit,
                None,
            )
        )
        a.cash += debit.net
        a.stages["trades"] += 1
        count["trades"] += 1
    require(
        count["signals"]
        == sum(count[k] for k in ("held", "budget", "capital", "competing", "trades", "empty", "band")),
        "REASONS",
    )
    require(a.cash == START + sum(a.net) and a.metric["over_cap"] == a.metric["margin_call"] == 0, "MARGIN")
    if observations is not None:
        observations.update(count)
    return a


def reconcile(a, b):
    require(a.cash == b.cash and a.net == b.net and len(a.orders) == len(b.orders), "BASELINE")
    for m, n in zip(a.orders, b.orders, strict=True):
        require(
            (m.begin, m.end, m.side, m.months, m.priced)
            == (n.begin, n.end, n.side, getattr(n, "months", (getattr(n, "month", None),)), n.priced),
            "BASELINE_TRADE",
        )


def changed(original, updated, label):
    def index(book):
        return {(o.begin, o.key): o for o in book.orders}

    x, y = index(original), index(updated)
    same = x.keys() & y.keys()
    require(
        all((x[k].priced, x[k].months, x[k].side) == (y[k].priced, y[k].months, y[k].side) for k in same), "SAME_CLOSE"
    )
    dropped = sorted(x.keys() - same)
    gained = sorted(y.keys() - same)
    inserted = [k for k in gained if k[1] == NEW]
    restored = [k for k in gained if k[1] != NEW]
    rows = []
    for desc, changes, indexed, mul in [("失去", dropped, x, -1), ("恢复", restored, y, 1), ("加入", inserted, y, 1)]:
        for k in changes:
            r = indexed[k]
            label_month = " ".join(z + ("多" if r.side * (1 - 2 * j) == 1 else "空") for j, z in enumerate(r.months))
            rows.append(
                [
                    *label,
                    desc,
                    LABEL[r.key],
                    label_month,
                    DAYS[r.begin],
                    DAYS[r.end],
                    point(r.leg.start),
                    point(r.leg.end),
                    cny(r.priced.net),
                    cny(mul * r.priced.net),
                ]
            )
    delta = [b - a for a, b in zip(original.net, updated.net, strict=True)]
    included = [y[k].priced.net for k in inserted]
    incremental = sum(included)
    lost = sum(x[k].priced.net for k in dropped)
    extra = sum(y[k].priced.net for k in restored)
    require(sum(delta) == incremental + extra - lost == updated.cash - original.cash, "INCREMENT")
    annual = Counter()
    for day, v in zip(DAYS, delta, strict=True):
        annual[day[:4]] += v
    return (
        dict(
            inserted=len(included),
            added_net=incremental,
            dropped=len(dropped),
            lost_net=lost,
            restored=len(restored),
            restored_net=extra,
            same=len(same),
            net=sum(delta),
            annual=dict(annual),
            less_three=sum(delta) - sum(sorted((n for n in included if n > 0), reverse=True)[:3]),
            less_year=sum(delta) - max(annual.values()),
        ),
        delta,
        rows,
    )


def summarize(a, b, d, label, limits):
    return [
        *label,
        a["trades"],
        b["trades"],
        d["inserted"],
        cny(d["added_net"]),
        d["dropped"],
        cny(d["lost_net"]),
        d["restored"],
        cny(d["restored_net"]),
        cny(a["net"]),
        cny(b["net"]),
        cny(d["net"]),
        cny(a["ex3"]),
        cny(b["ex3"]),
        cny(a["dd"]),
        cny(b["dd"]),
        a["breach"],
        b["breach"],
        cny(d["less_three"]),
        cny(d["less_year"]),
        cny(min(z["low"] for z in limits)),
        cny(min(z["corrected"] for z in limits)),
        *[cny(d["annual"][str(y)]) for y in YEARS],
    ]


def study(check=False):
    data = load()
    selected = results()["primary"][TARGET]
    anchors = read(PREVIOUS / "watch-capacity.json.gz")
    profiles, phase = timing(data, selected)
    raw, _ = archive_series()
    output = {}
    deltas = {}
    drill = []
    exposures = {}
    for minutes, old in ((15, raw), (5, finer(raw))):
        for case in MOVES:
            key = str(minutes) + "/" + case
            incumbent = book(old, COMMON, case)[0]
            require(incumbent.metric == anchors[key]["books"][COMMON]["metric"], "CURRENT")
            prior = operate(old, SYMBOL, "band", case=case)
            solo = funded(old, data, (), minutes, case, True)
            compare = run(data, Policy(SYMBOL, IDEA, STOP), case)
            reconcile(solo, compare.account)
            if minutes == 15:
                fuel = operate(retry(old), "SHFE.fu", "fu_pp", case=case)
                require(
                    prior.metric["net"] == read(HERE / "watch-test.json.gz")["original"][case][PP]["metric"]["net"],
                    "PRIOR",
                )
                exposures[case] = {
                    name: compare_exposure(compare, q) for name, q in ((PP, prior), (FUEL, fuel), (COMMON, incumbent))
                }
            for name, active in ACCOUNTS.items():
                ident = key + "/" + name
                tag = [SETS[name], minutes, SCENARIOS[case]]
                baseline = funded(old, data, active, minutes, case, False)
                reconcile(baseline, prior if name == "pp" else incumbent)
                upgraded = funded(old, data, active, minutes, case, True)
                totals, deltas[ident], rows = changed(baseline, upgraded, tag)
                drill.extend(rows)
                output[ident] = dict(label=tag, original=baseline.metric, alternative=upgraded.metric, increment=totals)
    limits = [synchronized(deltas, w) for w in WIDTHS]
    report = []
    for key, body in output.items():
        body["bounds"] = [g[key] for g in limits]
        report.append(
            summarize(body["original"], body["alternative"], body["increment"], body["label"], body["bounds"])
        )
    save("pp-timing", TIMING, phase, check)
    save("pp-capacity", CHANGE, report, check)
    save("pp-changes", DRILL, drill, check)
    publish(FILENAME, dict(exposures=exposures, timing=profiles, comparisons=output), check)
    print("PP overlap checks", len(profiles), len(output), len(drill))


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    study(arg.parse_args().check)
