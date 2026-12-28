"""Only the operator's five products. Build deterministic signals on the previous validated derived K-line records."""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREVIOUS = HERE.parent / "overnight"
sys.path.insert(0, str(PREVIOUS))
from protect_rules import (  # noqa: E402,F401
    PRODUCTS,
    PP,
    CU,
    HOG,
    CF,
    Y,
    TIERS,
    NAMES,
    DAYS,
    YEARS,
    src,
    read,
    publish,
    require,
    prior,
    market,
)
from protect_book import Panel, Spec, SCENARIOS  # noqa: E402
from protect_eval import BOTH, STARTS  # noqa: E402,F401
from protect_source import history, unpack, archive  # noqa: E402

PLAN = read(HERE / "strategy.json")
PAIRS = read(HERE / "contrasts.json")["comparisons"]
RULES = PLAN["rules"]
SLOTS = PLAN["books"]
BENCHMARKS = PLAN["primary"]
POINTS = tuple(BENCHMARKS[g] for g in ("pair", "four", "five"))
STRESS_BOOKS = (POINTS[1], POINTS[2], "SA.HS.FC.YC.one", "SA.CA.HS.FC.YC.one")
TESTS = PLAN["statistical"]
require(
    tuple(PLAN["markets"]) == PRODUCTS
    and tuple(PLAN["starts"]) == STARTS
    and PLAN["market_dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["tiers"] == TIERS
    and tuple(TESTS["names"] + TESTS["extras"]) == SCENARIOS
    and prior.START == 100 * PLAN["capital"]
    and [len(RULES[p]) for p in PRODUCTS] == PLAN["singles"],
    "FROZEN_PLAN",
)


def universe():
    for p in PRODUCTS:
        for k in RULES[p]:
            yield Spec(p, k, ((p, k, TIERS[p]),), 1, TIERS[p])
    for group, *keys, policy in PLAN["lineups"]:
        rules = tuple((p, k, TIERS[p]) for p, k in zip(PRODUCTS, keys, strict=True) if k != "-")
        require(all(k in RULES[p] for p, k, _ in rules), "MARKET_RULE")
        name = ".".join([k for _, k, _ in rules] + [policy])
        yield Spec(group, name, rules, *SLOTS[policy])


SPECS = {s.name: s for s in universe()}
FAMILY = 2 * (len(SPECS) + 158)
CONTRASTS = 2 * len(PAIRS)
require(len(SPECS) == len(list(universe())) == 99 and FAMILY == 514 and CONTRASTS == 368, "PLAN_SIZE")
require(
    len({(a, b) for k, a, b in PAIRS}) == 184 and all(a != b and a in SPECS and b in SPECS for k, a, b in PAIRS),
    "PAIRS",
)
require(
    all(n in SPECS for n in STRESS_BOOKS) and tuple(p for p, k, t in SPECS[POINTS[1]].rules) == (PP, HOG, CF, Y),
    "WITHOUT_CU",
)


def allow_curve(method, c):
    """Use the first-hour level and lagged changes in two matched contracts. Missing term information fails closed."""
    if not c:
        return False
    level, week, month = c["level"], c["slope5"], c["slope20"]
    require(all(a in (-1, 0, 1) for a in (level, week, month)) and 0 <= c["neg"] <= 5, "CURVE")
    return {
        "veto5": not (level > 0 and week > 0),
        "notpositive": level <= 0,
        "weak5": week <= 0,
        "confirm5": level < 0 and week <= 0,
        "veto20": not (level > 0 and month > 0),
        "weak_both": week <= 0 and month <= 0,
        "persist": level < 0 and c["neg"] >= 4,
    }[method]


def select(p, method, day, facts, signal):
    """Entry policy never sees a path, fee outcome, completion code or future trade."""
    if method == "same":
        return "inherit"
    if p == PP:
        require(signal["side"] == -1, "SHORT")
        return "inherit" if allow_curve(method, facts["curve"]) else "skip"
    if p == CU:
        if method == "weekly":
            return "inherit" if facts["week"] == signal["side"] else "CL"
        if method == "friday_entry":
            return "CL" if date.fromisoformat(day).weekday() == 4 else "inherit"
        if method == "room_entry":
            return "CL" if signal["gap95"] > signal["distance"] else "inherit"
        require(method in ("joint_exit", "excess_reserve", "full_reserve"), "COPPER")
        return method
    if p == HOG:
        require(method == "efficient", "HOG")
        return "inherit" if facts["strong"] else "skip"
    require(p == CF, "COTTON")
    return "inherit" if signal["branch"] == {"peer_only": "peer", "breakout_only": "B0"}[method] else "skip"


def admitted(p, day, facts, menu):
    """Return every decision before resolving any path, including vetoes."""
    out = {}
    for k, (_, base, method) in RULES[p].items():
        if base not in menu:
            continue
        signal = {f: menu[base][f] for f in ("side", "branch", "distance", "gap95")}
        out[k] = (base, select(p, method, day, facts, signal))
    return out


def shared_terms(a, b):
    require(
        {k: v for k, v in a.items() if k not in ("exit", "paths")}
        == {k: v for k, v in b.items() if k not in ("exit", "paths")},
        "SAME_TERMS",
    )
    require(a["paths"].keys() == b["paths"].keys(), "SAME_SCENARIOS")


def first_exit(left, right, signal, trace):
    """The first exit trigger wins. Both potential stops share a common price process until then."""
    if isinstance(left, str) or isinstance(right, str):
        require(left == right and left in ("empty", "band"), "SAME_ATTEMPT")
        return left
    require(left["start"] == right["start"], "SAME_START")
    earlier, later = (left, right) if left["end"] <= right["end"] else (right, left)
    require(earlier["marks"][:-1] == later["marks"][: len(earlier["marks"]) - 1], "SAME_MARKS_BEFORE_EXIT")
    if earlier["end"] == later["end"]:
        require(earlier["marks"] == later["marks"] and earlier["costs"] == later["costs"], "SAME_EXECUTION")
    else:
        require(earlier["reason"] in ("shield", "guard"), "GUARD_ONLY")
    if not trace:
        return earlier
    require(left["r"] == right["r"] == signal["distance"], "SAME_INITIAL_R")
    require(earlier["carry"] == later["carry"][: len(earlier["carry"])], "SAME_GAPS")
    ca = left.get("checks", [])
    cg = right.get("checks", [])
    checks = []
    for u in range(len(earlier.get("checks", []))):
        when, profit, shield = ca[u]
        tick, value, guard, room = cg[u]
        require(when == tick and profit == value and when <= earlier["end"], "SAME_OBSERVATION")
        fail_r = profit is None or profit < signal["distance"]
        fail_gap = profit is None or profit < signal["friction"] or room < signal["gap95"]
        require(bool(shield) == fail_r and bool(guard) == fail_gap, "VISIBLE_GUARD")
        reason = shield or guard
        require(not checks or not checks[-1][2], "REPEATED_FAILURE")
        checks.append([when, profit, reason, room])
    if earlier["reason"] in ("shield", "guard"):
        require(checks and checks[-1][2] == earlier["reason"] and earlier["end"] >= checks[-1][0] + 15, "FIRST_EXIT")
    return {**earlier, "checks": checks}


def resolve(menu, base, code):
    e = menu[base]
    if code == "inherit":
        return e
    if code == "CL":
        shared_terms(e, menu["CL"])
        return menu["CL"]
    if code == "joint_exit":
        other = menu["CGP"]
        shared_terms(e, other)
        paths = {key: first_exit(path, other["paths"][key], e, key == "base") for key, path in e["paths"].items()}
        return {**e, "exit": "both_guards", "paths": paths}
    require(code in ("excess_reserve", "full_reserve"), "PROTECTION")
    extra = e["gap95"] if code == "full_reserve" else max(0, e["gap95"] - e["distance"])
    return {**e, "risk": e["risk"] + extra, "buffer": extra}


def build(*, verify=False, rows=None):
    if verify:
        archive()
    rows = history() if rows is None else rows
    require([r["day"] for r in rows] == list(DAYS), "COVERAGE")
    data = {p: [] for p in PRODUCTS}
    ledger = []
    controls = Counter()
    for row in rows:
        day = row["day"]
        for p in PRODUCTS:
            record = row["markets"][p]
            if isinstance(record, str):
                data[p].append(None)
                continue
            facts = record["facts"]
            menu = unpack(p, record)
            choices = admitted(p, day, facts, menu)
            events = {k: resolve(menu, key, op) for k, (key, op) in choices.items() if op != "skip"}
            if p == PP:
                require(("AV" in events) == ("SV" in menu), "PARALLEL_CURVE")
            if p == CF:
                require(("FC" in menu) == (("FB" in events) ^ ("FP" in events)), "SEPARATE_BRANCHES")
            data[p].append(events)
            for k, (base, op) in choices.items():
                if RULES[p][k][2] == "same":
                    controls[k] += 1
                    continue
                raw = menu[base]
                ledger.append(
                    dict(
                        p=p,
                        day=day,
                        key=k,
                        parent=base,
                        decision=op,
                        side=raw["side"],
                        contract=raw["months"][0],
                        cut=raw["cut"],
                        curve=facts.get("curve"),
                        week=facts["week"],
                        branch=raw["branch"],
                        distance=raw["distance"],
                        gap=raw["gap95"],
                        raw=raw["risk"],
                        effective=events[k]["risk"] if k in events else None,
                    )
                )
    require(
        all(controls[k] for p in PRODUCTS for k, (_, base, m) in RULES[p].items() if m == "same"), "MISSING_CONTROLS"
    )
    return Panel(DAYS, {p: tuple(v) for p, v in data.items()}), ledger
