"""Subset an existing project event tape locally. No SDK, quote, model, database or order connection."""

from __future__ import annotations
from collections import Counter
import gzip
import json

from riskbase import HERE, NAMES, read, require, src

GROUPS = ("known",)
REFERENCE = tuple(p for p in NAMES if p not in ("DCE.lh", "SHFE.fu"))
FIRST = "2021-01-01"
LAST = "2026-12-21"
WARMUP = 21
TRADING_DAYS = {"2021": 243, "2022": 242, "2023": 242, "2024": 242, "2025": 243, "2026": 234}


def code_valid(p, s, d):
    if not src.exact(p, s):
        return False
    yymm = s[len(p) :]
    mm = int(yymm[-2:])
    years = 10 ** (len(yymm) - 2)
    ahead = (int(yymm[:-2]) - d.year) % years * 12 + mm - d.month
    return 0 < ahead <= 36


def subset(records):
    """Do not import prior equity, choices, triggers, or indicator warm-up from before the requested years."""
    selected = [r for r in records if FIRST <= r[0] <= LAST]
    return [[*r[:5], [], {}] if i < WARMUP else r for i, r in enumerate(selected)]


def scoped_source(path):
    source = json.loads(gzip.decompress(path.read_bytes()))["series"]
    require(set(source) == set(NAMES), "MISSING_PRODUCTS")
    return {"series": {p: subset(source[p]) for p in NAMES}}


def verify_sample(group, obj):
    require(group in GROUPS, "UNSUPPORTED_PERIOD")
    require(read(HERE / "protocol.json")["sample"]["known"] == [FIRST, LAST], "WRONG_PROTOCOL")
    items = obj["series"]
    require(set(items) == set(NAMES), "MISSING_PRODUCTS")
    dates = [v[0] for v in items["DCE.pp"]]
    require(
        dates == sorted(set(dates))
        and dates[0] == "2021-01-04"
        and dates[-1] == LAST
        and Counter(x[:4] for x in dates) == TRADING_DAYS,
        "DATE_COVERAGE",
    )
    for p, values in items.items():
        expected = dates if p != "DCE.lh" else [t for t in dates if t >= "2021-01-11"]
        require([r[0] for r in values] == expected, "INSTRUMENT_DATES")
        require(not any(r[5] or r[6] for r in values[:WARMUP]), "OUT_OF_WINDOW_WARMUP")
        require(all(r[5] for r in values[WARMUP:]), "MISSING_HISTORY")
    minutes = sum(v[2] for seq in items.values() for v in seq)
    total = sum(len(seq) for seq in items.values())
    require((len(dates), total, minutes) == (1446, 14455, 5234835), "COVERAGE_CHANGED")
    return dict(
        first=dates[0],
        last=dates[-1],
        calendar=len(dates),
        days=total,
        minutes=minutes,
        year_counts=TRADING_DAYS,
        warmup_per_product=WARMUP,
        eligible_from={p: seq[WARMUP][0] for p, seq in items.items()},
    )
