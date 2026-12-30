"""Local 10:00 decisions. The decision functions take only completed observations or ratios."""

from __future__ import annotations

from dataclasses import dataclass
from math import log, sqrt, isqrt
from statistics import fmean
from spread_source import HERE, PRODUCTS, TIERS, read, require, market, prior
from panel import morning, micro_lookup, past, asof
from contracts import Setup

RULE = read(HERE / "rules.json")
DESIGN, PEERS = RULE["definitions"], RULE["peers"]
KEYS = tuple(DESIGN)
CASES = tuple(RULE["execution"]["cases"])
STATS = RULE["statistics"]
require(
    set(PEERS) == set(PRODUCTS) and len(KEYS) == 12 and len(KEYS) * len(TIERS) * len(PRODUCTS) == STATS["primary"],
    "DESIGN",
)
require(set(q[3] for q in PEERS.values()) == set(RULE["profiles"]), "MARKET_PROFILES")
require(all(p != v[0] and v[0] in PRODUCTS for p, v in PEERS.items()), "PEER_MAP")
require(CASES == (*prior.CASES, "quarter", "legging"), "CASES")


def sign(n):
    return (n > 0) - (n < 0)


def sd(y):
    center = fmean(y)
    return sqrt(fmean((v - center) ** 2 for v in y))


def changes(y):
    return [b - a for a, b in zip(y, y[1:])]


def rms(y):
    return sqrt(fmean(v * v for v in y))


def outside(last, previous):
    return int(last > max(previous)) - int(last < min(previous))


def width_rank(closes):
    require(len(closes) >= 59, "BAND_WARMUP")
    previous = closes[-59:]
    widths = [sd(previous[k : k + 20]) / fmean(previous[k : k + 20]) for k in range(40)]
    # Equal observations take the less favorable rank.
    return sum(x <= widths[-1] for x in widths)


@dataclass(frozen=True)
class Market:
    p: str
    symbol: str
    step: int
    closes: tuple
    tr14: int
    am: tuple
    prior_oi: int
    mult: int

    @property
    def ref(self):
        return self.am[-1][5]


def observed(x, i, p, s, daily, am):
    d = x.days[i]
    require(
        len(daily) >= 21 and [r[0] for r in daily[-21:]] == [market.minute(t) for t in x.days[i - 21 : i]],
        "SAME_DELIVERY",
    )
    require([r[0] for r in am] == [market.minute(d, u) for u in (540, 555, 570, 585)], "SIGNAL_CUTOFF")
    require(all(r[6] and r[5] > 0 for r in (*daily[-21:], *am)), "PRIOR_VOLUME")
    tr = sum(max(a[5], b[3]) - min(a[5], b[4]) for a, b in zip(daily[-15:-1], daily[-14:], strict=True))
    return Market(
        p, s, market.grid(p, d), tuple(r[5] for r in daily), tr, tuple(am), daily[-1][7], market.costs(p)[0].mult
    )


def sample(x, i, p):
    """No overnight reference from another delivery, and no future close in the features."""
    if not x.primary(i, p):
        return "prelisting"
    old = past(x, i, p, True)
    if isinstance(old, str):
        return old
    d = x.days[i]
    s, t = x.codes(i, p)
    micro = micro_lookup().get((d, p, s))
    if not micro:
        return "micro"
    dig = asof(x, i, p, old)
    if not dig:
        return "morning"
    h = [x.daily[p, s][market.minute(v)] for v in x.days[i - 61 : i]]
    if min(b[6] for b in h) < 1:
        return "empty_history"
    a = observed(x, i, p, s, h, morning(x.bars[i, p, s], d))
    require(a.tr14 == old[1] and a.closes[-1] == old[2], "DAILY_UNITS")
    far = None
    b = morning(x.bars.get((i, p, t), ()), d)
    dates = [x.daily[p, t].get(market.minute(v)) for v in x.days[i - 21 : i]]
    if len(b) == 4 and all(r and r[6] for r in (*dates, *b)):
        far = observed(x, i, p, t, dates, b)
    single = {
        k: dig[k]
        for k in (
            "am",
            "am_net",
            "q",
            "place",
            "turn",
            "escape",
            "weekly",
            "week",
            "night",
            "late",
            "jump",
            "build",
            "rel",
            "oi",
            "d20",
        )
    }
    single.update(m1=micro["m1"], m5=micro["m5"], month=int(d[5:7]))
    spans = [r[3] - r[4] for r in h[-7:]]
    a45 = a.am[:3]
    band = a.closes[-20:]
    center = fmean(band)
    single.update(
        nr=spans[-1] == min(spans),
        bw=width_rank(a.closes),
        bb=sign(a.ref - center) if abs(a.ref - center) > 2 * sd(band) else 0,
        quiet=14 * (max(t[3] for t in a45) - min(t[4] for t in a45)) * 100 <= 35 * a.tr14,
        fire=int(a.ref > max(t[3] for t in a45)) - int(a.ref < min(t[4] for t in a45)),
        volume=3 * a.am[-1][6] > sum(t[6] for t in a45),
    )
    return a, far, single


def profile(tag, z, d):
    return {
        "night": z["night"] * d > 0,
        "crop": z["month"] in (3, 4, 5, 9, 10, 11),
        "volume": z["turn"] >= 1.2,
        "late": z["late"] * d > 0,
        "weekly": z["weekly"] * d > 0,
        "build": z["build"] > 0,
        "daygap": z["jump"] * d > 0,
        "participation": z["oi"] > 0 and z["turn"] > 1,
        "micro": (z["m1"] + z["m5"]) * d > 0,
        "weekturn": z["week"] * d > 0 and z["turn"] > 1,
    }[tag]


def squeeze(p, z):
    direction = sign(z["am"])
    f = z["fire"]
    return dict(
        Q1=direction if z["nr"] and z["escape"] == direction and z["q"] * direction >= 0 else 0,
        Q2=direction if z["bw"] <= 12 and z["bb"] == direction and z["place"] * direction >= 0.4 else 0,
        Q3=f if z["rel"] < 1 and z["quiet"] and z["volume"] and not (z["m1"] * f < 0 and z["m5"] * f < 0) else 0,
        Q4=direction
        if z["rel"] <= 0.85
        and abs(z["am"]) >= 0.15
        and z["place"] * direction >= 0.4
        and profile(PEERS[p][3], z, direction)
        else 0,
    )


def regression(x, y):
    """Regress primary returns on peer returns. Zero variance has no hedge signal."""
    require(len(x) == len(y) == 20, "PAIR_SAMPLE")
    mx, my = fmean(x), fmean(y)
    sx, sy = sd(x), sd(y)
    if not sx or not sy:
        return 0, 0, 0
    cov = fmean((u - mx) * (v - my) for u, v in zip(x, y, strict=True))
    beta = cov / sy**2
    noise = sd([a - beta * b for a, b in zip(x, y, strict=True)])
    return beta, cov / (sx * sy), noise


def differences(a, b):
    cash = [x * a.mult - y * b.mult for x, y in zip(a.closes[-21:], b.closes[-21:], strict=True)]
    ratio = [log(x / y) for x, y in zip(a.closes[-21:], b.closes[-21:], strict=True)]
    step = changes(cash)

    def spread(k):
        return a.am[k][2] * a.mult - b.am[k][2] * b.mult

    return (cash, ratio, rms(step), a.ref * a.mult - b.ref * b.mult, spread(0), spread(-1))


def paired(a, b, z):
    cash, ratios, scale, now, op, _ = differences(a, b)
    r = ratios[-20:]
    last = log(a.ref / b.ref)
    hour = last - log(a.am[0][2] / b.am[0][2])
    q = last - log(a.am[-1][2] / b.am[-1][2])
    gap = fmean(r) - r[-1]
    revert = sign(gap)
    edge = outside(last, r)
    beta, corr, noise = regression(changes(list(map(log, a.closes[-21:]))), changes(list(map(log, b.closes[-21:]))))

    def lag(index):
        return beta * log(b.ref / b.am[index][2]) - log(a.ref / a.am[index][2])

    residual = lag(0)
    follow = sign(residual)
    trend = sign(cash[-1] - cash[-6])
    return dict(
        P1=revert
        if sd(r) > 0 and abs(gap) >= 1.25 * sd(r) and hour * revert >= 0.10 * abs(gap) and z["am"] * revert > 0
        else 0,
        P2=edge if z["am_net"] * edge > 0 and q * edge > 0 else 0,
        P3=follow
        if corr >= 0.2
        and noise > 1e-12
        and abs(residual) > 0.5 * noise
        and follow * lag(-1) < 0
        and z["q"] * follow > 0
        else 0,
        P4=trend
        if trend * (cash[-1] - cash[0]) > 0 and z["weekly"] * trend > 0 and trend * (now - op) >= 0.10 * scale
        else 0,
    )


def curve(a, b, z):
    cash, r, _, now, _, q = differences(a, b)
    last = log(a.ref / b.ref)
    short = r[-1] - r[-6]
    long = r[-1] - r[0]
    side = sign(short)
    edge = outside(last, r[-20:])
    move = (a.am[-1][7] / max(1, a.prior_oi)) - (b.am[-1][7] / max(1, b.prior_oi))
    gap = fmean(cash[-20:]) - cash[-1]
    fade = sign(gap)
    direct = sign(now)
    return dict(
        T1=side
        if short * long > 0
        and abs(short) > abs(long) / 4
        and abs(short) >= 0.5 * sd(changes(r))
        and side * (last - r[-1]) > 0
        else 0,
        T2=edge if min(a.prior_oi, b.prior_oi) > 0 and move * edge > 0 else 0,
        T3=fade if abs(gap) >= sd(cash[-20:]) and (now - cash[-1]) * fade > 0 and (now - q) * fade > 0 else 0,
        T4=direct if z["d20"] * direct > 0 and z["am"] * direct > 0 and (cash[-1] - cash[-6]) * direct >= 0 else 0,
    )


def candidates(p, data):
    if isinstance(data[p], str):
        return {}, {}
    a, b, z = data[p]
    votes = squeeze(p, z)
    peers = {k: None for k in votes}
    if b:
        c = curve(a, b, z)
        votes.update(c)
        peers.update({k: b if k != "T4" else None for k in c})
    peer = data[PEERS[p][0]]
    if not isinstance(peer, str):
        c = paired(a, peer[0], z)
        votes.update(c)
        peers.update({k: peer[0] for k in c})
    return votes, peers


def terms(a, b, side):
    """Simultaneous plan based only on the signal prices. Money in fen."""
    require(side in (-1, 1), "SIGNAL")
    legs = (a, b) if b else (a,)
    tc = sum(g.mult * g.step for g in legs)
    if b:
        cash = differences(a, b)[0]
        total = sum(c * c for c in changes(cash))
        # Integer ceiling of the root mean square (including the tick floor).
        value = isqrt(total // 20)
        dist = loss = max(4 * tc, value + int(value * value * 20 < total))
    else:
        dist = max(4, prior.ceil(4 * a.tr14, 70 * a.step)) * a.step
        loss = a.mult * dist
    risk = loss + 4 * tc
    reserve = 0
    bands = tuple(max(2, prior.ceil(k.tr14, 56 * k.step)) * k.step for k in legs)
    for k, band in zip(legs, bands, strict=True):
        fee, rate, shock = market.costs(k.p)
        upper = k.ref + band + 2 * k.step
        opening = fee.fee(upper, fee.start)
        closing = max(fee.fee(upper + prior.ceil(loss, k.mult), v) for v in (fee.old, fee.today))
        risk += shock * (opening + closing)
        reserve += prior.ceil(upper * rate * k.mult, 10000) + shock * opening
    return Setup(
        tuple(k.p for k in legs),
        tuple(k.symbol for k in legs),
        (side, -side)[: len(legs)],
        tuple(k.ref for k in legs),
        bands,
        dist,
        2 * dist,
        0,
        risk,
        reserve,
    )
