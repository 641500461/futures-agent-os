"""Prospective admission fields for the five-market study. Only prior data and completed signal facts are visible."""

from __future__ import annotations

from collections import deque
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PRIOR = HERE.parents[1] / "2026-12-28" / "balance"
sys.path.insert(0, str(PRIOR))
import balance_rules as old  # noqa:E402
from balance_rules import (  # noqa:E402,F401
    PRODUCTS,
    PP,
    CU,
    HOG,
    CF,
    Y,
    DAYS,
    YEARS,
    TIERS,
    NAMES,
    Panel,
    Spec,
    SCENARIOS,
    BOTH,
    STARTS,
    require,
    read,
    publish,
    src,
    prior,
    history,
    unpack,
)
from protect_book import operate, summary  # noqa:E402,F401

PLAN = read(HERE / "strategy.json")
EXTRA = read(HERE / "diagnostics.json")
RULES = PLAN["rules"]
PRIMARY = PLAN["primary"]
TESTS = PLAN["statistics"]
PAIRS = PLAN["comparisons"]
FAMILY = TESTS["account_family"]
CONTRASTS = TESTS["pair_family"]
WINDOWS = tuple(EXTRA["windows"])
DATES = tuple(PLAN["dates"])
COPPER = RULES[CU]
LABELS = tuple(k for k in COPPER if k not in ("CA", "CFS"))
TRIPLE = PRIMARY["three"]
TARGET = PRIMARY["four"]
WITH_CU = PRIMARY["five"]
WITHOUT_HOG = PRIMARY["metal"]
BENCH = TARGET.replace("YT", "YC")
PARENTS = (TARGET, BENCH, TRIPLE, TRIPLE.replace("YT", "YC"))
TIMES = ("stress", "plus5_stress", "plus10_stress", "combined")


def tier(p, k):
    return PLAN["budget"]["DCE.lh HL"] if k == "HL" else TIERS[p]


def accounts():
    for scope, name, *keys in PLAN["accounts"]:
        rules = tuple((p, k, tier(p, k)) for p, k in zip(PRODUCTS, keys, strict=True) if k)
        require(all(k in RULES[p] for p, k, t in rules), "PROPOSAL_NAME")
        if len(rules) == 1:
            p, k, limit = rules[0]
            require(p == scope and k == name, "INDIVIDUAL")
        else:
            require(name == ".".join([k for p, k, t in rules] + ["one"]), "PORTFOLIO_KEY")
            limit = PLAN["budget"]["overall"]
        yield Spec(scope, name, rules, 1, limit)


SPECS = {s.name: s for s in accounts()}
require(
    DATES == (DAYS[0], DAYS[-1])
    and tuple(PLAN["markets"]) == PRODUCTS
    and tuple(PLAN["starts"]) == STARTS
    and PLAN["capital"] * 100 == prior.START
    and PLAN["budget"]["overall"] == 5000
    and TIERS[PP] == 1500,
    "FROZEN_SCOPE",
)
require(len(SPECS) == len(PLAN["accounts"]) == 143 and FAMILY == 2 * (257 + len(SPECS)), "ACCOUNT_FAMILY")
require(
    len(PAIRS) == len({frozenset((a, b)) for _, a, b in PAIRS}) == 331
    and CONTRASTS == 2 * (184 + len(PAIRS))
    and all(a in SPECS and b in SPECS and a != b for _, a, b in PAIRS),
    "PAIR_FAMILY",
)
require(all(TESTS[k] == old.TESTS[k] for k in ("widths", "draws", "wider")), "SAME_BOOTSTRAP")
require(len(set(WINDOWS)) == 16 and all(n in SPECS for n in WINDOWS), "ADDITIONAL_BOOKS")


def with_copper(parent, key):
    p, *rest = parent.split(".")
    name = ".".join((p, key, *rest))
    require(SPECS[name].without(CU).rules == SPECS[parent].rules, "CU_BASE")
    return name


def labels(side, week, move20, strong, gap, previous):
    """Compute necessary labels without a price path, an account, or even the execution scenario."""
    require(side in (-1, 1) and week in (-1, 0, 1) and move20 in (-1, 0, 1) and type(strong) is bool, "VISIBLE_SIGNS")
    require(len(previous) <= 60 and gap >= 0 and all(q >= 0 for q in previous), "PREVIOUS_GAPS")
    w = week == side
    m = move20 == side
    ordered = sorted(previous)
    center = ordered[29] + ordered[30] if len(ordered) == 60 else None
    gates = [
        "CWY" if w else "CWN",
        "CDY" if m else "CDN",
        "CEY" if strong else "CEN",
        "C" + str(int(w) + int(m)),
        "CUp" if side == 1 else "CDn",
    ]
    if center is not None:
        gates.append("CGL" if gap * 2 <= center else "CGH")
    require(set(gates) <= set(LABELS), "FROZEN_GATES")
    return dict(
        side=side,
        week=week,
        move20=move20,
        efficient=strong,
        gap=gap,
        median_twice=center,
        history=len(ordered),
        labels=gates,
    )


def build(*, verify=False, rows=None):
    rows = history() if rows is None else rows
    base, _ = old.build(verify=verify, rows=rows)
    table = {p: [] for p in PRODUCTS}
    previous = deque(maxlen=60)
    decisions = {}
    for i, row in enumerate(rows):
        day = row["day"]
        for p in PRODUCTS:
            record = row["markets"][p]
            if isinstance(record, str):
                table[p].append(None)
                continue
            menu = base.signals[p][i]
            events = {k: v for k, v in menu.items() if k in RULES[p]}
            if p in (CF, Y):
                archive = unpack(p, record)
                for k in ("FW", "FT") if p == CF else ("YR",):
                    if k in archive:
                        events[k] = archive[k]
            if p == HOG and "HS" in events:
                events["HL"] = events["HS"]
            if p == CU:
                z = record["facts"]
                gap = record["extra"]["buffer"]
                q = events.get("CA")
                if q:
                    require(q["gap95"] == gap and q["cut"] == 600, "FROZEN_1000")
                    gates = labels(q["side"], z["week"], z["move20"], z["strong"], gap, previous)
                    decisions[day] = dict(**gates, contract=q["months"][0], risk=q["risk"], distance=q["distance"])
                    events.update({k: q for k in gates["labels"]})
                previous.append(gap)
            table[p].append(events)
    signals = {p: tuple(seq) for p, seq in table.items()}
    require(all(len(signals[p]) == len(DAYS) for p in PRODUCTS), "COVERAGE")
    require(
        all(any(t and k in t for t in signals[p]) for p in PRODUCTS for k in RULES[p] if k not in LABELS),
        "ARCHIVED_SIGNALS",
    )
    require(len(decisions) == 90, "CU_COUNT")
    return Panel(DAYS, signals), decisions
