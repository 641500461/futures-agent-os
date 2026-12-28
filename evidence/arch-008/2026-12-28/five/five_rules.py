"""Only previously observable features enter each decision. Independent of account and realized P&L."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "rotation"
sys.path.insert(0, str(PREV))
import rotation_rules as old  # noqa:E402
from medium_data import records  # noqa:E402
from medium_rules import PEERS, adjusted  # noqa:E402
from medium_source import start, outpath  # noqa:E402
from spread_signals import CASES  # noqa:E402

read, publish, require = old.read, old.publish, old.require
DAYS, YEARS, PP, CU, HOG = old.DAYS, old.YEARS, old.PP, old.CU, old.HOG
src, source, market, prior = old.src, old.source, old.market, old.prior
ROOT = HERE.parents[3]
RUNTIME = ROOT / ".runtime" / "arch008-20261228-five"
PLAN = read(HERE / "strategy.json")
PRODUCTS = tuple(PLAN["products"])
CF, Y = "CZCE.CF", "DCE.y"
NAMES = {p: old.NAMES[p] for p in PRODUCTS}
PRIMARY = dict(zip(PRODUCTS, PLAN["primary"], strict=True))
ANCHOR = dict(zip(PRODUCTS, PLAN["anchors"], strict=True))
TIERS = PLAN["tiers"]
SECONDARY = PLAN["secondary"]
IDEAS = PLAN["strategies"]
PAIRS = PLAN["comparisons"]
PRIORITY = PRODUCTS[:2]
SOURCES = tuple(sorted({p for k in (HOG, CF, Y) for p in (k, *PEERS[k])}))
require(PRODUCTS == (PP, CU, HOG, CF, Y), "PRODUCTS")
require(old.source.ROOT == ROOT and PLAN["task"] == "ARCH-008" and PLAN["mode"] == "pure_script", "SCOPE")
require(
    tuple(PLAN["tests"]["scenarios"]["names"]) == CASES and (PLAN["first"], PLAN["last"]) == (DAYS[0], DAYS[-1]),
    "ARCHIVE",
)
require(
    PLAN["capital"] * 100 == prior.START == 100000000
    and TIERS == {p: 1500 if p == PP else 5000 for p in PRODUCTS}
    and SECONDARY == {PP: 5000, HOG: 10000},
    "CAPITAL",
)
require(
    sum(map(len, IDEAS.values())) == 43
    and all({PRIMARY[p], ANCHOR[p], *(k for pair in PAIRS[p] for k in pair)} <= IDEAS[p].keys() for p in PRODUCTS),
    "GRID",
)


def fixed(p):
    return [(k, t) for t in (TIERS[p], SECONDARY.get(p)) if t for k in IDEAS[p]]


@lru_cache(maxsize=1)
def relative(year):
    """Prior return windows from the project's closed medium partitions. No same-day changes."""
    require(year in YEARS, "PEER_YEAR")
    last = max(i for i, d in enumerate(DAYS) if int(d[:4]) == year)
    seq = {p: [None] * start(p) for p in SOURCES}
    for y in YEARS:
        if y > year:
            break
        require(outpath(y).is_file(), "MISSING_YEAR")
        raw = records(y)["series"]
        for p in SOURCES:
            for d, s, ret, *_ in raw[p]:
                i = len(seq[p])
                require(
                    DAYS[i] == d and i <= last and (type(ret) is int or (ret is None and i == start(p))),
                    "RETURN_ALIGNMENT",
                )
                seq[p].append(ret)
        del raw
    require(all(len(a) == last + 1 for a in seq.values()), "PEER_LENGTH")
    return seq


def strength(seq, p, i):
    if i < 125:
        return None
    own, a, b = (seq[q][i - 125 : i] for q in (p, *PEERS[p]))
    if any(None in t for t in (own, a, b)):
        return None
    return adjusted(own, [(v + w) / 2 for v, w in zip(a, b, strict=True)])


def augment(p, a, h, z, seq, i):
    """Discretize facts at 10:00. The retest reducer separately observes completed quarters."""
    if p == PP:
        return {}
    if p == CU:
        jumps = sorted(abs(o[2] - c[5]) for c, o in zip(h[:-1], h[1:], strict=True))
        require(len(jumps) == 60, "GAP_SAMPLE")
        return {"buffer": jumps[56] * a.mult}
    score = strength(seq, p, i)
    u = old.sign(score) if score is not None else 0
    prev = h[-1]
    high = max(r[3] for r in a.am) > prev[3]
    low = min(r[4] for r in a.am) < prev[4]
    failed = int(low and not high and a.ref > prev[4]) - int(high and not low and a.ref < prev[3])
    return dict(
        residual=u,
        significant=score is not None and abs(score) >= 1,
        level24=old.sign(24 * h[-1][5] - sum(r[5] for r in h[-24:])),
        failed=failed,
        nr=bool(z["nr"]),
    )


@dataclass(frozen=True, order=True)
class Intention:
    side: int
    cut: int
    age: int
    exit: str
    leg: str


def decide(p, z, extra):
    signals = old.decide(p, z)
    if p == PP:
        c = z["curve"]
        r = signals.get("B2")
        if r and c and not (c["level"] == c["slope5"] == -r[0]):
            signals["PV"] = r
        if "P5" in signals or "PV" in signals:
            signals["PM"] = signals.get("P5") or signals["PV"]
    if p in (HOG, CF, Y):
        side = extra["residual"]
        if side and extra["significant"] and z["first"] and side == z["net"] == extra["level24"]:
            signals["peer"] = (side, 600, 20)
        fixed_signal = signals.get(ANCHOR[p])
        if fixed_signal and fixed_signal[0] == side:
            signals["confirm"] = fixed_signal
        b = signals.get("B0")
        if p == CF:
            candidate = signals.get("peer")
            if candidate and (not b or candidate[0] == b[0]):
                signals["blend"] = candidate
            elif b and not candidate:
                signals["blend"] = b
        if p == Y:
            if b and b[0] == z["week"]:
                signals["aligned"] = b
            if extra["nr"] and z["breakout"] and z["breakout"] == z["week"]:
                signals["nr"] = (z["week"], 600, 8)
        if p in (HOG, Y):
            if z["strong"]:
                if p == Y and "aligned" in signals:
                    signals["switch"] = signals["aligned"]
                if p == HOG and "T0" in signals and signals["T0"][0] == side:
                    signals["switch"] = signals["T0"]
            elif z["net"] and z["net"] == extra["failed"]:
                signals["switch"] = (z["net"], 600, 8)
    answer = {}
    for k, (_, rule, kind) in IDEAS[p].items():
        if rule not in signals:
            continue
        side, cut, age = signals[rule]
        if rule == "PM":
            rule = "P5" if "P5" in signals else "PV"
        if kind == "split":
            kind = "lock" if rule == "P5" else "fade"
        if rule == "blend":
            rule = "peer" if "peer" in signals else "B0"
        if rule == "switch":
            rule = "trend" if z["strong"] else "reversal"
        require(side in (-1, 1) and age in (8, 20) and old.entry(cut) >= cut + 15, "SIGNAL")
        answer[k] = Intention(side, cut, age, kind, rule)
    return answer
