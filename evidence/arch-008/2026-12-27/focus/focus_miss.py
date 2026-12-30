"""Availability experiments. Recompute cash and overlapping signals after a counterfactual missed opening."""

from __future__ import annotations

import argparse
from types import SimpleNamespace
import numpy as np

from focus_rules import read, require, publish, source, src, market, HERE, DAYS, YEARS
from focus_eval import BOTH, RESULT, OFFSET, concentration
from focus_walk import load_until, panel, Panel
from focus_clock import DATA, KEY
from focus_tables import replay, amount
from spread_eval import validate_book
from spread_account import operate, matched
from spread_stability import file_buffer
from cashbook import price

PLAN = read(HERE / "miss-plan.json")
OUTPUT = HERE / "availability.json.gz"
N = PLAN["replicates"]
SEED = PLAN["seed"]
require(N == 20000 and tuple(PLAN["cases"]) == BOTH and PLAN["origin"] == [2021, 2023], "AVAILABILITY_PLAN")
RANDOM = ("miss05", "miss10", "miss20")
CLOCK = ("clock", "clock10")
LABELS = dict(miss05="漏掉5%", miss10="漏掉10%", miss20="漏掉20%", clock="随机时点", clock10="随机时点且漏掉10%")
YEARMASK = ("2025", "2026")


def window(x, key, begin):
    return Panel(x.days[begin:], {key: x.tables[key][begin:]})


def drop(x, key, tier, case, days):
    values = tuple(False if day in days else e for day, e in zip(x.days, x.tables[key], strict=True))
    book = operate(Panel(x.days, {key: values}), case, key, tier)
    validate_book(book, case)
    return book


def veto(x, base, key, tier, case):
    entries = sorted(((base.days[t.begin], t.priced.net) for t in base.orders), key=lambda v: (-v[1], v[0]))

    def evaluate(dates):
        alt = drop(x, key, tier, case, dates)
        diff = matched(base, alt)
        return dict(
            net=alt.metric["net"],
            count=alt.metric["trades"],
            breach=alt.metric["breach"],
            new=diff["added"],
            lost=diff["displaced"],
            delta=diff["delta"],
            new_net=diff["added_net"],
            lost_net=diff["displaced_net"],
            annual=alt.metric["annual"],
        )

    checks = []
    for d, v in entries:
        row = evaluate({d})
        require(row["lost"] >= 1, "NO_OMISSION")
        row.update(day=d, skipped=v, secondary=row["delta"] + v)
        checks.append(row)
    m = concentration(base)

    def top3(avoid=None):
        return [day for day, v in entries if v > 0 and day[:4] != avoid][:3]

    best = m["best_year"]
    expel = {d for d in x.days if d[:4] == best}
    triple = top3()
    other = top3(best)
    full = evaluate(expel.union(other))
    require(not best or not full["annual"][best], "YEAR_EXCLUSION")
    return dict(
        singles=checks,
        three=dict(dates=triple, static=base.metric["ex3"], **evaluate(set(triple))),
        joint=dict(year=best, dates=other, static=m["after_both"], **full),
    )


def draw(index, experiment, n):
    require(experiment in RANDOM + CLOCK + ("control",) and n > 0, "EXPERIMENT")
    fraction = {"control": 0, "miss05": 5, "miss10": 10, "miss20": 20, "clock": 0, "clock10": 10}[experiment]
    gates = np.random.default_rng([SEED, index, 0]).integers(0, 100, n, dtype=np.int16)
    if experiment in CLOCK:
        slots = np.random.default_rng([SEED, index, 1]).integers(0, 16, n, dtype=np.int8)
    else:
        slots = np.zeros(n, dtype=np.int8)
    slots[gates < fraction] = -1
    return slots


def codes(paths, case):
    # Sentinel option -1 is a suppression before admission. A no-fill path never reserves a slot.
    net = []
    age = []
    for raw in paths:
        if isinstance(raw, str):
            require(raw in ("empty", "band"), "UNRESOLVED")
            net.append(0)
            age.append(0)
        else:
            leg = price(SimpleNamespace(**raw), case)
            net.append(leg.net)
            age.append(len(leg.pnl))
    return np.array(net + [0], np.int64), np.array(age + [0], np.int16)


def sample(x, key, tier, case, offset, tape, experiment, *, n=N, pace=None):
    require(DAYS[offset : offset + len(x.days)] == x.days, "CALENDAR")
    clock = experiment in CLOCK
    require(not clock or (key == KEY and tape), "CU_ONLY")
    cash = np.full(n, source.START, np.int64)
    busy = np.full(n, -1, np.int32)
    years = {year: np.zeros(n, np.int64) for year in dict.fromkeys(d[:4] for d in x.days)}
    count = np.zeros(n, np.int32)
    breach = np.zeros(n, np.int32)
    signals = np.zeros(n, np.int32)
    columns = {p: list(x.tables[key]) for p in sorted({0, n // 3, n // 2, n - 1})}
    for i, event in enumerate(x.tables[key]):
        if not event:
            continue
        today = x.days[i]
        paths = tape[today] if clock else [event["paths"]["base"]]
        require(len(paths) == (16 if clock else 1), "OPENING_GRID")
        slots = draw(i + offset, experiment, n)
        signals += slots >= 0
        for col, vals in columns.items():
            slot = slots[col]
            vals[i] = False if slot < 0 else dict(event, paths={"base": paths[slot]})
        net, days = codes(paths, case)
        cap = np.minimum(tier * 100, cash * tier // 1_000_000)
        # No trade until the session after exit. All registered tiers are at most 1% and CNY 10k.
        duration = days[slots]
        admitted = (i > busy) & (duration > 0) & (cap >= event["risk"]) & (cash >= event["reserve"])
        funded = np.where(admitted, net[slots], 0)
        busy[admitted] = i + duration[admitted] - 1
        cash += funded
        breach += (-funded > cap) & admitted
        count += admitted
        years[today[:4]] += funded
        if pace and i % 11 == 0:
            pace.pace()
    for c, values in columns.items():
        b = operate(Panel(x.days, {key: tuple(values)}), case, key, tier)
        validate_book(b, case)
        require(
            (b.cash, b.signals, b.metric["trades"], b.metric["breach"]) == (cash[c], signals[c], count[c], breach[c]),
            "CASH_REPLAY",
        )
        require(b.metric["annual"] == {y: v[c] for y, v in years.items()}, "YEAR_REPLAY")
    require(np.array_equal(sum(years.values()), cash - source.START), "YEAR_SUM")
    return cash - source.START, years, count, breach


def summarize(net, years, count, breach):
    n = len(net)

    def positive(x):
        return int(np.count_nonzero(x > 0))

    def ranks(x):
        ordered = np.sort(x)
        return [int(ordered[(n - 1) * k // 100]) for k in (5, 50, 95)]

    return dict(
        n=n,
        net=ranks(net),
        fills=ranks(count),
        positive=positive(net),
        positive_years={y: positive(v) for y, v in years.items()},
        recent=positive(np.minimum(*(years[y] for y in YEARMASK))),
        all=positive(np.min(list(years.values()), axis=0)),
        breach=positive(breach),
    )


def study(history, tape, scores, pace):
    reports = []
    for p, tags in PLAN["targets"].items():
        full = panel(history, p)
        for tag in tags:
            row = scores[p]["accounts"][tag]
            key, tier = row["key"], row["tier"]
            for offset in (0, OFFSET):
                x = window(full, key, offset)
                for case in BOTH:
                    base, _ = replay(full, None, row, case, bool(offset))
                    require(base.days == x.days, "PERIOD")
                    cases = RANDOM + CLOCK if key == KEY else RANDOM
                    args = (x, key, tier, case, offset, tape)
                    control = sample(*args, "control", n=5)
                    expected = base.metric
                    require(
                        np.all(control[0] == expected["net"])
                        and np.all(control[2] == expected["trades"])
                        and np.all(control[3] == expected["breach"]),
                        "ORIGINAL",
                    )
                    daily = veto(x, base, key, tier, case)
                    trials = {e: summarize(*sample(*args, e, pace=pace)) for e in cases}
                    reports.append(
                        dict(
                            p=p,
                            tag=tag,
                            case=case,
                            year=x.days[0][:4],
                            net=expected["net"],
                            annual=expected["annual"],
                            trials=trials,
                            **daily,
                        )
                    )
                    if pace:
                        pace.pace()
            src.log(tag, "availability scenarios", len(cases))
    return reports


def export(reports, check):
    head = "品种 账户 起始年 成本 原净额元 "
    f, w = file_buffer(
        head
        + "模拟 次数 成交中位 净额5%元 净额中位元 净额95%元 总额为正次数 逐年均正次数 2025和2026均正次数 至少一次亏损超限次数"
    )
    g, s = file_buffer(
        head
        + "漏单日 原交易净额元 重算净额元 净变化元 后续变化元 新增 原成交消失 新增净额元 消失原净额元 超限笔数 2025净额元 2026净额元"
    )
    h, t = file_buffer(head + "排除年 排除日期组 直接扣减后元 重算净额元 后续变化元 新增 原成交消失 成交 超限笔数")
    for rep in reports:
        keys = [
            market.NAMES[rep["p"]],
            rep["tag"],
            rep["year"],
            "基础" if rep["case"] == "base" else "加压",
            amount(rep["net"]),
        ]
        for k, b in rep["trials"].items():
            w.writerow(
                [
                    *keys,
                    LABELS[k],
                    b["n"],
                    b["fills"][1],
                    *map(amount, b["net"]),
                    b["positive"],
                    b["all"],
                    b["recent"],
                    b["breach"],
                ]
            )
        for r in rep["singles"]:
            s.writerow(
                [
                    *keys,
                    r["day"],
                    *map(amount, [r["skipped"], r["net"], r["delta"], r["secondary"]]),
                    r["new"],
                    r["lost"],
                    amount(r["new_net"]),
                    amount(r["lost_net"]),
                    r["breach"],
                    *[amount(r["annual"][y]) for y in YEARMASK],
                ]
            )
        for kind in ("three", "joint"):
            r = rep[kind]
            t.writerow(
                [
                    *keys,
                    r.get("year"),
                    " ".join(r["dates"]),
                    amount(r["static"]),
                    amount(r["net"]),
                    amount(r["net"] - r["static"]),
                    r["new"],
                    r["lost"],
                    r["count"],
                    r["breach"],
                ]
            )
    for name, buf in (("availability", f), ("omit-entry", g), ("omit-group", h)):
        publish(HERE / f"{name}.csv", buf.getvalue().encode("utf-8-sig"), check)
    publish(OUTPUT, reports, check)


def run(check=False):
    history = load_until(YEARS[-1] + 1)
    reports = study(history, read(DATA)["entries"], read(RESULT)["products"], src.Pacer())
    export(reports, check)
    print(
        len(reports),
        "bases",
        sum(len(b["singles"]) for b in reports),
        "single deletions",
        sum(len(b["trials"]) for b in reports) * N,
        "perturbations",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
