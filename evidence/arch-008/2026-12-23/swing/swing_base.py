"""Bindings to the project's local K-line and cost metadata. All cash is integer fen."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
import gzip
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
ORIGINAL = HERE.parents[1] / "2026-12-22/variety-research"
INTRADAY = HERE.parent / "risk-first"
sys.path.insert(0, str(INTRADAY))
from riskbase import NAMES, START, terms, require, src, old, fee_mult  # noqa: E402

require(Path(src.__file__).resolve().parent == ORIGINAL, "SOURCE_BINDING")
WORK = ROOT / ".runtime/arch008-20261223-swing"
PLAN = json.loads((HERE / "plan.json").read_bytes())
FIRST, LAST = PLAN["scope"]
WARMUP = 62
YEARS = tuple(range(2021, 2027))
HOLDS = PLAN["plans"]
CASES = ("base", "double", "stress", "delay", "combined", "shorter", "longer", "reverse", "thin")
SCOPES = ("one", "budget")
PRODUCTS = tuple(NAMES)
MAX_HOLD = max(x[0] for x in HOLDS.values()) * 5 // 4
require(START == 100_000_000 and len(NAMES) == 10 and set(NAMES) == set(src.PRODUCTS), "SCOPE")
require(FIRST == "2021-01-04" and LAST == "2026-12-21", "RANGE")


def read(path):
    data = path.read_bytes()
    return json.loads(gzip.decompress(data) if path.suffix == ".gz" else data)


def encode(obj, pretty=False):
    return (
        json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            indent=2 if pretty else None,
            allow_nan=False,
            separators=None if pretty else (",", ":"),
        )
        + "\n"
    ).encode()


def publish(path, data, check=False):
    if not isinstance(data, bytes):
        content = encode(data, pretty=path.suffix == ".json")
        data = gzip.compress(content, compresslevel=5, mtime=0) if path.suffix == ".gz" else content
    if check or path.exists():
        same = path.is_file() and (
            gzip.decompress(path.read_bytes()) == gzip.decompress(data)
            if path.suffix == ".gz"
            else path.read_bytes() == data
        )
        require(same, "ARTIFACT_DIFFERS_" + path.name)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        with tmp.open("xb") as f:
            f.write(data)
        tmp.replace(path)


def ceil(a, b=1):
    return -(-a // b)


@lru_cache(maxsize=None)
def costs(p):
    mult, long, short, *_ = terms(p)
    return old.economics(p), max(long, short), fee_mult(p)


@lru_cache(maxsize=None)
def grid(p, d):
    return old.tick(p, date.fromisoformat(d))


@lru_cache(maxsize=1)
def dates():
    meta = read(INTRADAY / "known.events.json.gz")["series"]
    require(set(meta) == set(PRODUCTS), "NO_BENCHMARK")
    expected = {p: {r[0]: (r[1], r[2]) for r in rows} for p, rows in meta.items()}
    days = tuple(expected["DCE.pp"])
    require(days == tuple(sorted(set(days))) and len(days) == 1446 and (days[0], days[-1]) == (FIRST, LAST), "DATES")
    for p in PRODUCTS:
        require(tuple(expected[p]) == days[5 if p == "DCE.lh" else 0 :], "PRODUCT_DATES")
    return days, expected


def lots(p, day):
    return dates()[1][p].get(day, ("", 0))


def limit(equity):
    return max(0, min(100_000, equity // 1000, 1_000_000, equity // 100))


def scope():
    src.scope()
    use = src.USE
    require(
        {900, 86400} <= set(use["duration_seconds"]) and use["history"][0] <= FIRST < LAST <= use["history"][1], "GRANT"
    )
    allowed = [(d.isoformat(), m) for d, _, m in src.calendar() if FIRST <= d.isoformat() <= LAST]
    days, expected = dates()
    require(tuple(d for d, _ in allowed) == days, "SOURCE_CALENDAR")
    for d, m in allowed:
        require(all((m[p] or "") == expected[p].get(d, ("", 0))[0] for p in PRODUCTS), "SOURCE_ROLL")
    return days
