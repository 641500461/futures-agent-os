"""Historical-only volatility veto against the three previous watches. No live inputs or writes."""

from __future__ import annotations
import argparse
import sys
from medium_source import HERE, PREV, INDEX, DAYS, YEARS, WARM, read, require, publish
from medium_data import records
from medium_rules import profile, regime

sys.path.insert(0, str(PREV / "session-study"))
from watch_capacity import book as shared_account, PP, CORN, FUEL  # noqa: E402
from specialized_eval import archive_series  # noqa: E402
from entry_diagnostics import retry  # noqa: E402
from cashbook import operate  # noqa: E402

PREVIOUS = PREV / "session-study"
PLAN = read(HERE / "watch-plan.json")
SINGLE = (PP, CORN, FUEL)
COMMON = "three_retry"
MODES = ("original", "aligned", "avoid")
MOVES = ("base", "stress")
require(list(SINGLE + (COMMON,)) == PLAN["accounts"] and list(MODES) == PLAN["variants"], "WATCH")
TICKERS = [k.split("/")[0] for k in SINGLE]
FILE = HERE / "watch-test.json.gz"


def states():
    values = {p: [] for p in TICKERS}
    for y in YEARS:
        portion = records(y)
        for p in TICKERS:
            for d, s, v, *_ in portion["series"][p]:
                require(len(values[p]) == INDEX[d], "WATCH_DATE")
                values[p].append(v)
    return {
        d: {p: regime(profile(v[i - 125 : i])["percentile"]) for p, v in values.items()} if i >= WARM else {}
        for i, d in enumerate(DAYS)
    }


def exposed(name, status):
    symbols = ("SHFE.fu", "DCE.pp") if name == FUEL else (name.split("/")[0],)
    return any(status[p] == "turbulent" for p in symbols)


def gate_row(row, status, mode):
    result = {}
    for name in SINGLE:
        p, key = name.split("/")
        if key not in row["events"].get(p, {}):
            continue
        admit = mode == "original" or (INDEX[row["day"]] >= WARM and (mode == "aligned" or not exposed(name, status)))
        result[p] = {key: row["events"][p][key] if admit else 0}
    return dict(day=row["day"], events=result)


def metrics(rows, states_by_day, case):
    changed = retry(rows)
    books = {}
    for name in (*SINGLE, COMMON):
        if name == COMMON:
            ledger = shared_account(rows, name, case)[0]
        else:
            p, key = name.split("/")
            ledger = operate(changed if name == FUEL else rows, p, key, case=case)
        m = ledger.metric
        require(not m["incomplete"] and m["over_cap"] == 0, "WATCH_BUDGET")
        facts = {}
        for r in ledger.orders:
            key = r.key if name == COMMON else name
            day = ledger.days[r.begin]
            states_now = states_by_day[day]
            flag = exposed(key, states_now) if states_now else None
            identity = "/".join([key, day, *r.months, str(r.side)])
            require(identity not in facts, "ORDER_KEY")
            facts[identity] = [key, day, ledger.days[r.end], flag, r.priced.net]
        books[name] = dict(metric=m, events=facts)
    return books


def changes(base, after):
    old = base["events"]
    new = after["events"]
    require(all(t[3] is False for t in new.values()), "FILTER")
    out = {}
    for key, items, dates in (
        ("excluded", old, old.keys() - new.keys()),
        ("newly_available", new, new.keys() - old.keys()),
        ("retained", old, new.keys() & old.keys()),
    ):
        out[key] = dict(count=len(dates), net=sum(items[k][-1] for k in dates))
    require(all(old[k] == new[k] for k in old.keys() & new.keys()), "SHARED_MATCH")
    out["delta"] = after["metric"]["net"] - base["metric"]["net"]
    require(out["delta"] == out["newly_available"]["net"] - out["excluded"]["net"], "FILTER_CASH")
    return out


def check_original(baseline):
    previous = read(PREVIOUS / "watch-history.json")["records"]
    portfolios = read(PREVIOUS / "watch-capacity.json.gz")
    for case in MOVES:
        for name in (*SINGLE, COMMON):
            m = baseline[case][name]["metric"]
            expected = (
                portfolios["15/" + case]["books"][COMMON]["metric"]
                if name == COMMON
                else previous[name][case]["all_through_monday"]
            )
            for f in ("annual", "counts", "net", "trades", "fee", "slip", "dd", "breach", "ex3"):
                require(m[f] == expected[f], "WATCH_ORIGINAL_" + f.upper())


def evaluate(check=False):
    signal = states()
    rows, _ = archive_series()
    require([r["day"] for r in rows] == list(DAYS), "CONTROL_DAYS")
    test = {}
    for mode in MODES:
        decisions = [gate_row(row, signal[row["day"]], mode) for row in rows]
        test[mode] = {case: metrics(decisions, signal, case) for case in MOVES}
    check_original(test["original"])
    for case in MOVES:
        for name, book in test["avoid"][case].items():
            book["changes"] = changes(test["aligned"][case][name], book)
    publish(FILE, test, check)
    print("watch baseline and sensitivity", len(MODES) * len(MOVES) * len(PLAN["accounts"]), DAYS[WARM])


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
