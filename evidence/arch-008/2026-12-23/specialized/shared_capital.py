"""A single simulated position across archived controls. Never sum independently funded returns."""

from __future__ import annotations

import argparse
from collections import Counter
from market_scope import HERE, PRODUCTS, NAMES, prior, read, publish, require
from specialized_rules import CONTROLS
from specialized_eval import quantiles
from specialized_tables import save_table, money, NAMES_CASE
from swing_book import Account, opening, summary, price, Fill
from swing_tape import read_product
from swing_fit import schedule_of, trained_for, TARGETS
from swing_paths import Result, event_id

MODES = {"pair": "两条旧规则全期回看", "first": "十品种首次入选后固定", "annual": "十品种每年再选"}
OUT = HERE / "common-capital.json"


def hold_first(mapping):
    current = None
    values = {}
    for year, k in sorted(mapping.items()):
        if not current and k:
            current = k
        values[year] = current
    return values


def schedules():
    archive = {year: read(trained_for(year)) for year in TARGETS}
    annual = {p: schedule_of(p, "budget", "own", archive) for p in PRODUCTS}
    first = {p: hold_first(annual[p]) for p in PRODUCTS}
    pair = {p: {year: study.key for year in prior.YEARS} for p, study in CONTROLS.items()}
    return {"pair": pair, "first": first, "annual": annual}


def select_offer(proposals, cap, equity, counts):
    """Only the selected order can inspect matching. A miss uses the day's entire opportunity."""
    for offer in sorted(proposals):
        _, _, p, _, _, _, risk, margin = offer
        if risk > cap or margin > equity:
            counts["budget" if risk > cap else "margin"] += 1
            continue
        return offer
    return None


def account(inputs, plans, mode, case):
    begin = "2021" if mode == "pair" else "2023"
    days = [s for s in prior.dates()[0] if s >= begin]
    a = Account("common", "budget", case, days, [0] * len(days))
    counts = Counter()
    occupied = -1
    variant = case if case in ("shorter", "longer", "delay") else "delay" if case == "combined" else "base"
    for i, d in enumerate(days):
        offers = []
        for rank, p in enumerate(PRODUCTS):
            k = plans.get(p, {}).get(int(d[:4]))
            r = inputs[p].get(d)
            if not k or not r or not r.ready:
                continue
            term, side = opening(p, r, k)
            if not side:
                continue
            risk, margin = r.checks[term]
            slot = int(prior.lots(p, d)[1] == 225)
            offers.append((slot, rank, p, k, term, side, risk, margin))
        counts["signals"] += len(offers)
        if i <= occupied:
            counts["held"] += len(offers)
            a.stages["occupied"] += 1
            continue
        cap = prior.limit(a.cash)
        selected = select_offer(offers, cap, a.cash, counts)
        if not selected:
            a.stages["no_admission"] += 1
            continue
        counts["competing"] += sum(s > selected for s in offers)
        _, _, p, k, term, sign, risk, margin = selected
        side = -sign if case == "reverse" else sign
        row = inputs[p][d]
        outcome = row.paths[event_id(term, side, variant)]
        if isinstance(outcome, str):
            require(outcome in ("empty", "band"), "SHARED_NO_QUOTE")
            a.stages[outcome] += 1
            counts[outcome] += 1
            continue
        leg = Result(*outcome)
        posted = price(p, leg, case)
        occupied = i + len(posted.pnl) - 1
        require(occupied < len(days) and days[occupied][:4] == d[:4], "YEAR_CROSS")
        require(not a.orders or a.orders[-1].leg.end_minute < leg.start_minute, "CONCURRENT_ENTRY")
        a.orders.append(Fill(k, side, row.symbol, i, occupied, a.cash, cap, risk, margin, leg, posted))
        a.net[i : occupied + 1] = posted.pnl
        a.cash += posted.net
        a.stages["trades"] += 1
        counts["trades"] += 1
    require(sum(a.stages.values()) == len(days) and sum(counts.values()) == 2 * counts["signals"], "SHARED_EVENTS")
    return a, counts


def compute(check=False):
    plans = schedules()
    included = {p for v in plans.values() for p, t in v.items() if any(t.values())}
    frames = {p: ({v.date: v for v in read_product(p)} if p in included else {}) for p in PRODUCTS}
    rows = []
    cases = {}
    for i, mode in enumerate(MODES):
        cases[mode] = {}
        for case in prior.CASES:
            a, counts = account(frames, plans[mode], mode, case)
            m = summary(a)
            pnl = Counter()
            for t in a.orders:
                p = next(q for q in PRODUCTS if t.month.startswith(q) and t.month[len(q) :].isdigit())
                pnl[p] += t.priced.net
            require(sum(pnl.values()) == m["net"], "SHARED_ATTRIBUTION")
            q = [quantiles(a.net, w, [20261223, 801, i, w]) for w in (10, 20)] if case == "base" else []
            cases[mode][case] = dict(metrics=m, proposals=counts, contribution=pnl, blocks=q)
            rows.append(
                [
                    MODES[mode],
                    NAMES_CASE[case],
                    counts["signals"],
                    counts["held"],
                    counts["competing"],
                    counts["budget"],
                    m["trades"],
                    money(m["gross"]),
                    money(m["fee"]),
                    money(m["slip"]),
                    money(m["penalty"]),
                    money(m["net"]),
                    m["pct"],
                    money(m["dd"]),
                    m["dd_pct"],
                    m["winrate"],
                    m["factor"],
                    money(m["ex3"]),
                    m["breach"],
                    *[money(m["annual"].get(str(y))) for y in prior.YEARS],
                    *[money(pnl[p]) for p in PRODUCTS],
                ]
            )
    publish(OUT, dict(schedules=plans, results=cases), check)
    save_table(
        "common-capital.csv",
        "口径 情景 信号 持仓冲突 同日冲突 预算拦截 笔数 毛额元 手续费元 滑点元 薄量扣减元 净额元 收益率% 最大回撤元 回撤% 胜率% 盈利因子 剔除最佳三笔元 超限次数".split()
        + [str(y) + "年元" for y in prior.YEARS]
        + [NAMES[p] + "贡献元" for p in PRODUCTS],
        rows,
        check,
    )
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    compute(parser.parse_args().check)
