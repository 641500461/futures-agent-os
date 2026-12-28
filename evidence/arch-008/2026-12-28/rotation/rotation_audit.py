"""Audit derived contract, clock, budget, adverse-fill and cash receipts. No access to vendor sessions."""

from __future__ import annotations
import argparse
from collections import Counter, deque
from rotation_rules import (
    HERE,
    DAYS,
    PRODUCTS,
    YEARS,
    PRIMARY,
    PROFILES,
    source,
    prior,
    market,
    src,
    publish,
    read,
    require,
)
from rotation_source import history, part, unpack
from rotation_walk import MODES
from rotation_eval import RESULT, args, accounts
from rotation_breadth import OUT as BREADTH, GROUP, ORDERS
from spread_audit import trading_times, LAST
from spread_signals import profile, sign, CASES
from focus_audit import priced
from focus_eval import BOTH, OFFSET


AUDIT = HERE / "checks.json"
MINUTES = {600: 630, 615: 630, 645: 660, 660: 675, 675: 810, 690: 810}
DELAY = {630: 645, 660: 675, 675: 810, 810: 825}


def inspect_path(p, i, event, case, path):
    if isinstance(path, str):
        require(path in ("band", "empty"), "MISSING_EXIT")
        return path
    day = DAYS[i]
    minute = MINUTES[event["cut"]]
    if case == "delay":
        minute = DELAY[minute]
    elif case in ("plus5", "plus10"):
        minute += int(case[4:])
    require(
        minute >= event["cut"] + 15 and path["start"] == market.minute(day, minute) and path["end"] >= path["start"],
        "SIGNAL_DELAY",
    )
    session = source.INDEX[path["through"]]
    age = event["age"] * {"shorter": 3, "longer": 5}.get(case, 4) // 4
    require(
        day[:4] == path["through"][:4] and 0 <= session - i <= age and len(path["marks"]) == session - i + 1,
        "CASH_DATES",
    )
    require(
        path["start"] in trading_times(p, i)
        and path["end"] in trading_times(p, session)
        and path["end"] % (15 if case == "quarter" else 5) == 0,
        "CLOCK",
    )
    (s,) = event["months"]
    require(all(prior.lots(p, DAYS[k])[0] == s for k in range(i - 1, session)), "CROSSED_DELIVERY")
    roll = prior.lots(p, DAYS[session])[0] != s
    reason = path["reason"]
    require(reason in ("time", "roll", "stop", "cut") and path["margin"] > 0 and path["gap"] in (0, 1), "REASON")
    require(reason == "stop" or (reason == "roll") == roll, "WRONG_ROLL")
    require(not path["gap"] or reason == "stop", "GAP")
    if reason == "time":
        require(session - i == age, "AGE")
    if reason == "cut":
        require(session in LAST and path["end"] >= market.minute(DAYS[session], 885), "CLOSE_OUT")
    (charges,) = path["costs"]
    fee, rate, shock = market.costs(p)
    require(
        min(charges[:4]) >= 0
        and charges[4:] == [fee.mult * market.grid(p, day), fee.mult * market.grid(p, DAYS[session]), shock]
        and rate > 0,
        "FEE_TERMS",
    )
    running = 0
    if case == "base":
        require(len(path["trace"]) == len(path["marks"]), "TRACE_SIZE")
    for off, (change,) in enumerate(path["marks"]):
        running += change
        require(change % (fee.mult * market.grid(p, DAYS[i + off])) == 0, "PRICE_UNIT")
        if case == "base":
            tlo, low, thi, high, finish = path["trace"][off]
            require(
                path["start"] <= min(tlo, thi) <= max(tlo, thi) <= finish <= path["end"]
                and {tlo, thi, finish} <= trading_times(p, i + off)
                and low <= running <= high,
                "TRACE",
            )
    require(path["worst"] <= min(0, running), "WORST")
    if case == "base":
        require(path["trace"][-1][-1] == path["end"], "FINAL_MARK")
    return reason


def verify_input(r, old, counters):
    require(old["day"] == r["day"], "COMPARE_DAYS")
    ix = source.INDEX[r["day"]]
    for p, value in r["markets"].items():
        tally = counters[p]
        require((p in old["markets"]) == isinstance(value, dict), "COVERAGE")
        if isinstance(value, str):
            tally["skipped"] += 1
            continue
        tally["ready"] += 1
        require(
            ix >= 62
            and ix not in LAST
            and prior.lots(p, DAYS[ix - 62])[0]
            and prior.lots(p, DAYS[ix])[0] == prior.lots(p, DAYS[ix - 1])[0],
            "DAY_ELIGIBLE",
        )
        z = old["markets"][p]["facts"]
        v = value["facts"]
        u, b, q = map(sign, (z["am_net"], z["am"], z["q"]))
        expected = dict(
            am=b,
            move20=sign(z["d20"]),
            week=sign(z["weekly"]),
            net=u if u == q else 0,
            breakout=b if sign(z["escape"]) == b and b * q >= 0 else 0,
            narrow=z["bw"] <= 12,
        )
        require(all(v[k] == m for k, m in expected.items()), "HISTORIC_FACTS")
        menu = unpack(p, value)
        if p not in PRIMARY:
            parent, tag, _ = PROFILES[p]
            require(("X" in menu) == (parent in menu and profile(tag, z, menu[parent]["side"])), "FILTER")
        for signal in value["events"]:
            tally["events"] += 1
            for k, path in signal["paths"].items():
                status = inspect_path(p, ix, signal, k, path)
                tally["paths"] += 1
                tally[status] += 1


def examine(rows, pace):
    index = 0
    tally = {p: Counter() for p in PRODUCTS}
    for n in range(24):
        ref = read(part(source.HERE / "receipts", n))["series"]
        for r in ref:
            verify_input(rows[index], r, tally)
            index += 1
        pace.pace()
    meta = read(HERE / "collection.json")["coverage"]
    require(index == len(DAYS) and all(tally[p]["events"] == meta[p]["decisions"] for p in PRODUCTS), "CENSUS")
    return tally


def posting(days, menu, terms, case, target):
    """Book one day at a time. Re-evaluate entry limits only on a flat day before looking up the outcome."""
    balance = high = source.START
    daily = deque()
    annual = Counter()
    total = Counter()
    events = Counter()
    curve = []
    count = 0
    for d, options in zip(days, menu, strict=True):
        assignment = terms[int(d[:4])]
        key, amount = assignment or (None, None)
        e = options.get(key) if key and options else None
        total["signals"] += int(bool(e))
        if daily:
            require(key is not None, "CASH_WITH_POSITION")
            total["held"] += int(bool(e))
            kind = "occupied"
        elif key is None:
            kind = "cash"
        elif not e:
            kind = "unavailable" if options is None else "idle"
        else:
            cap = min(1_000_000, balance // 100, min(source.START, balance) * amount // 1_000_000)
            if e["risk"] > cap:
                kind = "budget"
            elif e["reserve"] > balance:
                kind = "capital"
            else:
                trade = priced(e, case)
                if isinstance(trade, str):
                    kind = trade
                else:
                    kind = "trades"
                    count += 1
                    daily.extend(trade["net"])
                    end = trade["end"]
                    total["breach"] += int(-sum(daily) > cap)
                    for k in ("fee", "slip", "gross", "penalty"):
                        total[k] += trade[k]
        events[kind] += 1
        change = daily.popleft() if daily else 0
        balance += change
        curve.append(change)
        high = max(high, balance)
        total["dd"] = max(total["dd"], high - balance)
        annual[d[:4]] += change
        if kind in ("trades", "occupied") and not daily:
            require(d == end, "TERMINAL_DAY")
    require(not daily and events == Counter(target["stages"]) and count == target["trades"], "POST_COUNTS")
    require(
        all(total[k] == target[k] for k in ("fee", "slip", "gross", "penalty", "dd", "signals", "held", "breach")),
        "POST_COSTS",
    )
    require(balance - source.START == target["net"] == sum(curve) and dict(annual) == target["annual"], "POST_NET")
    return curve


def audit_accounts(rows, results, pace):
    totals = Counter()
    for p in PRODUCTS:
        inputs = [unpack(p, r["markets"][p]) for r in rows]
        for name in accounts(p):
            setup = args(p, name)
            schedule = setup.get("policy") or {y: (setup["key"], setup["tier"]) for y in YEARS}
            trial = results[p][name]
            for section, cases in (("metrics", CASES), ("recent", BOTH)):
                if name in MODES and section == "recent":
                    require(all(trial["metrics"][c] == trial[section][c] for c in BOTH), "ADAPTIVE_RECENT")
                    continue
                first = OFFSET if section == "recent" or name in MODES else 0
                for case in cases:
                    target = trial[section][case]
                    values = posting(DAYS[first:], inputs[first:], schedule, case, target)
                    totals["equity_days"] += len(values)
                    totals["positions"] += target["trades"]
                    totals["cases"] += 1
            pace.pace()
    return totals


def audit_allocations(rows, results, pace):
    # Rebuild the decision list cutoff by cutoff. Never consult the later candidates to choose a fill.
    choices = {p: [unpack(p, r["markets"][p]) for r in rows] for p in PRODUCTS}
    tally = Counter()
    for key, pools in results["pooled"].items():
        for order in ORDERS:
            for group, markets in GROUP.items():
                for case in BOTH:
                    balance = source.START
                    receipts = []
                    pending = deque()
                    for i, d in enumerate(DAYS):
                        if not pending:
                            cap = min(source.START, balance) // 200
                            hits = [
                                (p, choices[p][i][key])
                                for p in markets
                                if choices[p][i]
                                and key in choices[p][i]
                                and choices[p][i][key]["risk"] <= cap
                                and choices[p][i][key]["reserve"] <= balance
                            ]
                            if not hits:
                                continue
                            cutoff = min(e["cut"] for _, e in hits)
                            same = sorted((p, e["risk"]) for p, e in hits if e["cut"] == cutoff)
                            p, _ = (min if order == "small" else max)(same, key=lambda x: x[1])
                            event = choices[p][i][key]
                            fill = priced(event, case)
                            if not isinstance(fill, str):
                                receipts.append((i, p, event["months"][0], balance, sum(fill["net"])))
                                pending.extend(fill["net"])
                        balance += pending.popleft() if pending else 0
                    saved = pools[order][group]
                    positions = saved["detail"][case]["positions"]
                    require(
                        receipts == [(a[0], a[2], a[3], a[5], a[11]) for a in positions] and not pending, "ALLOCATION"
                    )
                    require(balance - source.START == saved["metrics"][case]["net"], "NET_ALLOCATION")
                    tally["cases"] += 1
                    tally["positions"] += len(receipts)
        pace.pace()
    return tally


def run(check=False):
    rows = history()
    pace = src.Pacer()
    data = dict(
        paths=examine(rows, pace),
        accounts=audit_accounts(rows, read(RESULT)["products"], pace),
        allocation=audit_allocations(rows, read(BREADTH), pace),
    )
    publish(AUDIT, data, check)
    print("checked", data["accounts"], data["allocation"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
