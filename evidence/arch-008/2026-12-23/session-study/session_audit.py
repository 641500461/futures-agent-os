"""Match every derived execution path to the dated exchange schedule and fee grid. Never reauthenticate."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
from datetime import datetime
from math import isfinite
from session_source import (
    STUDY,
    PREVIOUS,
    PRODUCTS,
    CLOCKS,
    LIVES,
    FIRST,
    LAST,
    prior,
    minute,
    read,
    grid,
    costs,
    publish,
    require,
)
from session_collect import binding, DEST, intervals, data_file, FEATURES, TRAILING
from session_ledger import tape
from swing_tape import labels
from panel import micro_lookup

META = STUDY / "collection.json"


@lru_cache(maxsize=16000)
def valid(p, i):
    dates = prior.dates()[0]
    d = dates[i]
    n = prior.lots(p, d)[1]
    return {v + t for v in labels(d, n, dates[i - 1] if i else None) for t in (0, 5, 10)}


def signature_check(p, d, s, item):
    micro = micro_lookup()[d, p, s]
    v = item[1]
    require(len(v) == len(FEATURES) + len(TRAILING) and all(isfinite(x) for x in v), "BAD_VECTOR")
    fields = dict(zip(FEATURES + TRAILING, v, strict=True))
    require(
        (fields["trend"], fields["d3"], fields["m1"], fields["m5"])
        == (micro["weekly"], micro["d3"], micro["m1"], micro["m5"]),
        "MICRO_OR_DAILY_CHANGE",
    )
    require(v[-2:] == [q or 0 for q in item[0]] and len(item[0]) == 2 and set(item[0]) <= {-1, 0, 1, None}, "SIGNALS")


def audit_path(p, i, s, slot, k, leg):
    dates = prior.dates()[0]
    d = dates[i]
    if isinstance(leg, str):
        require(leg in ("band", "empty"), "UNCLOSED_PATH")
        return leg
    start, end, reason, thin, gap, tie, margin, marks, fees = leg
    require(reason in ("flat", "time", "cut", "roll", "stop", "target"), "BAD_REASON")
    require(all(v in (0, 1) for v in (thin, gap, tie)) and margin > 0 and marks, "BAD_PATH")
    j = i + len(marks) - 1
    require(j < len(dates) and dates[j][:4] == d[:4] and (k < 4 or j == i), "END_YEAR")
    close = dates[j]
    require(
        start == minute(d, CLOCKS[slot] + (20 if k % 4 == 1 else 5)) and start <= end and end in valid(p, j),
        "PATH_TIME",
    )
    horizon = (LIVES[slot] * (4, 4, 3, 5)[k % 4]) // 4
    require(j - i <= horizon and all(prior.lots(p, dv)[0] == s for dv in dates[i:j]), "STALE_ROLL")
    if reason == "time":
        require(j == i + horizon and k < 4, "HOLD")
    if reason == "roll":
        require(s != prior.lots(p, close)[0], "ROLL_DAY")
    if reason == "cut":
        require((j == len(dates) - 1 or dates[j + 1][:4] != d[:4]) and end >= minute(close, 885), "CUT_DAY")
    if reason == "flat":
        require(j == i and k >= 4 and end >= minute(d, (890, 890, 885, 895)[k % 4]), "FLAT_DAY")
    require((not tie and not gap) or reason == "stop", "BAD_STOP")
    mult = costs(p)[0].mult
    require(
        fees[4:] == [mult * grid(p, d), mult * grid(p, close)] and all(isinstance(v, int) and v > 0 for v in fees),
        "CHARGE",
    )
    require(all(isinstance(v, int) and v % mult == 0 for v in marks), "LOT_MARK")
    return reason


def survey(p, seq):
    dates, maps = prior.dates()
    dated = maps[p]
    require([v[0] for v in seq] == list(dated), "MARKET_GAP")
    years = defaultdict(Counter)
    signals = Counter()
    summaries = Counter()
    index = {day: i for i, day in enumerate(dates)}
    previous = ""
    rolls = []
    for pos, (d, s, why, slots) in enumerate(seq):
        i = index[d]
        require(dated[d][0] == s and len(slots) == 3, "WRONG_DELIVERY")
        counter = years[d[:4]]
        counter.update(days=1, minutes=dated[d][1], five=dated[d][1] // 5, quarters=dated[d][1] // 15)
        counter[why] += 1
        roll = bool(previous and previous != s)
        if roll:
            rolls.append([d, previous, s])
            counter["rolls"] += 1
        previous = s
        if pos < 62:
            require(why == "warm", "WARMUP")
        elif roll:
            require(why == "roll", "ROLL_SKIP")
        elif i + 1 == len(dates) or dates[i + 1][:4] != d[:4]:
            require(why == "end", "LAST_SESSION")
        require((why == "ready") == all(slots) and (not any(slots) or why in ("ready", "thin_clock")), "SLOT_COUNT")
        for t, item in enumerate(slots):
            if not item:
                continue
            signature_check(p, d, s, item)
            counter["slots"] += 1
            for u, side in enumerate(item[0]):
                signals[2 * t + u] += int(bool(side))
            require(len(item) == 4, "PAIR")
            for record in item[2:]:
                risk, margin, positions, unique = record
                require(
                    risk > 0
                    and margin > 0
                    and len(positions) == (4 if t == 2 else 8)
                    and set(positions) == set(range(len(unique))),
                    "MISSING_SCENARIO",
                )
                for k, n in enumerate(positions):
                    kind = audit_path(p, i, s, t, k, unique[n])
                    summaries[kind] += 1
                    if k % 4 != 1:
                        original = unique[positions[0]]
                        if isinstance(original, str):
                            require(unique[n] == original, "MATCHING_SHIFT")
                        else:
                            require(not isinstance(unique[n], str) and unique[n][0] == original[0], "CANDIDATE_CHANGED")
    return dict(
        first=seq[0][0],
        last=seq[-1][0],
        deliveries=len(set(r[1] for r in seq)),
        rolls=rolls,
        annual=dict(years),
        votes=dict(signals),
        paths=dict(summaries),
    )


def chunks():
    require(read(DEST / "sources.json") == binding(), "CHANGED_CODE")
    out = []
    for n, (lo, hi, _, _) in enumerate(intervals()):
        meta = read(DEST / f"{n:02}.done.json")
        info = read(data_file(n))
        require(
            meta["index"] == n
            and meta["stats"] == info["coverage"]
            and info["first"] == meta["first"]
            and info["last"] == meta["last"],
            "BROKEN_META",
        )
        require(set(info["series"]) == set(PRODUCTS), "PRODUCT_MISSING")
        out.append(meta)
    return out


def assemble():
    # Two products in memory per pass. Sealed archives are read offline.
    meta = chunks()
    for start in range(0, len(PRODUCTS), 2):
        rows = {p: [] for p in PRODUCTS[start : start + 2]}
        for n in range(len(meta)):
            data = read(data_file(n))
            for p in rows:
                rows[p].extend(data["series"][p])
            del data
        for p in tuple(rows):
            publish(STUDY / "tapes" / (p + ".json.gz"), rows.pop(p))
    publish(META, dict(first=FIRST, last=LAST, source_commit="73741d4", batches=meta))


def check_all(check):
    if not check:
        assemble()
    group = read(META)["batches"]
    require(len(group) == len(intervals()) == 24, "WINDOWS")
    control = read(PREVIOUS / "subbar-collection.json")["batches"]
    totals = Counter()
    for n, (lo, hi, _, _) in enumerate(intervals()):
        ref = group[n]
        dates = prior.dates()[0]
        require((ref["index"], ref["first"], ref["last"]) == (n, dates[lo], dates[hi - 1]), "WINDOW_RANGE")
        require(datetime.fromisoformat(ref["started"]).tzinfo and 1 <= ref["attempts"] <= 2, "COLLECTED")
        for p in PRODUCTS:
            require(ref["stats"][p]["main5"] == control[n]["counts"][p]["main5"], "PREVIOUS_FIVE")
    details = {}
    for p in PRODUCTS:
        audit = survey(p, tape(p))
        actual = sum((Counter(r["stats"][p]) for r in group), Counter())
        record = sum((Counter(v) for v in audit["annual"].values()), Counter())
        require(record["five"] == actual["main5"] == record["quarters"] * 3 == 3 * actual["main_bars"], "FIVE_BARS")
        require(
            record["days"] == actual["main_days"] and record["warm"] == 62 and record["slots"] == actual["slots"],
            "DAYS",
        )
        totals.update(record)
        totals["deliveries"] += audit["deliveries"]
        totals["path_tests"] += sum(audit["paths"].values())
        details[p] = audit
    require(
        (totals["days"], totals["five"], totals["deliveries"], totals["rolls"]) == (14455, 1046967, 285, 275),
        "UNMATCHED_COVERAGE",
    )
    require(totals["path_tests"] == sum(sum(r["paths"].values()) for r in details.values()), "PATH_SUM")
    publish(STUDY / "coverage.json", dict(totals=totals, markets=details), check)
    print("coverage", dict(totals), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    check_all(parser.parse_args().check)
