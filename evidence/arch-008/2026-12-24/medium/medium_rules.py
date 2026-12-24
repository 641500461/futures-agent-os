"""Causal votes. Each input contains only completed observations available at the preceding close."""

from __future__ import annotations
from math import sqrt
from medium_source import PRODUCTS, IDEAS, require, start, WARM

PEERS = {
    "DCE.pp": ("SHFE.fu",),
    "CZCE.CF": ("DCE.pp", "DCE.m"),
    "DCE.c": ("DCE.m",),
    "SHFE.fu": ("DCE.pp", "DCE.y"),
    "SHFE.au": ("SHFE.cu",),
    "SHFE.cu": ("DCE.i",),
    "DCE.lh": ("DCE.c", "DCE.m"),
    "DCE.i": ("SHFE.cu",),
    "DCE.m": ("DCE.y", "DCE.c"),
    "DCE.y": ("DCE.m", "SHFE.fu"),
}
assert tuple(PEERS) == PRODUCTS
LABELS = {
    "trend": "三段中期趋势",
    "persist": "分段趋势延续",
    "cross": "十品种相对强弱",
    "residual": "扣除同组走势",
    "fade": "周边沿回摆",
    "specific": "品种专属",
    "avoid": "高波暂停",
    "switch": "防守切换",
    "follow": "高波顺势切换",
    "blend": "趋势与排名共振",
}
LOCAL = {
    "DCE.pp": "燃料油领先与聚丙烯跟进",
    "CZCE.CF": "棉花新旧作换季量价",
    "DCE.c": "玉米与豆粕偏离收复",
    "SHFE.fu": "燃料油相对化工与油脂加速",
    "SHFE.au": "黄金与沪铜分化",
    "SHFE.cu": "铜铁同向增仓",
    "DCE.lh": "猪粮强弱反转",
    "DCE.i": "铁矿石反向减仓衰竭",
    "DCE.m": "豆粕与豆油轮动",
    "DCE.y": "油脂与燃料共振",
}


def sign(x):
    return int(x > 0) - int(x < 0)


def regime(value):
    return "quiet" if value <= 0.25 else "turbulent" if value >= 0.75 else "normal"


def standardized(x):
    total = sum(v * v for v in x)
    return round(sum(x) / sqrt(total), 7) if total else 0.0


def profile(x):
    require(len(x) == 125 and all(isinstance(t, int) for t in x), "RETURN_WINDOW")
    prefix = [0]
    for t in x:
        prefix.append(prefix[-1] + t * t)
    history = [prefix[j] - prefix[j - 20] for j in range(20, len(x))]
    v = prefix[-1] - prefix[-21]
    pct = sum((r < v) * 2 + (r == v) for r in history) / (len(history) * 2)
    return dict(
        z20=standardized(x[-20:]),
        z60=standardized(x[-60:]),
        z120=standardized(x[-120:]),
        z5=standardized(x[-5:]),
        old=standardized(x[-120:-60]),
        mid=standardized(x[-60:-20]),
        percentile=round(pct, 7),
        rms20=round(sqrt(v / 20), 4),
    )


def adjusted(x, y):
    """Demeaned 105-day slope, excluding the last 20 days. No trade in the peer."""
    require(len(x) == len(y) == 125, "PEER_WINDOW")
    a, b = x[:-20], y[:-20]
    n = len(b)
    denominator = n * sum(z * z for z in b) - sum(b) ** 2
    if denominator <= 0:
        return None
    slope = (n * sum(u * v for u, v in zip(a, b, strict=True)) - sum(a) * sum(b)) / denominator
    beta = max(-2, min(2, slope))
    return standardized([u - beta * v for u, v in zip(x[-20:], y[-20:], strict=True)])


def ranked(value, values):
    if len(values) != len(PRODUCTS):
        return 0
    z = sorted(values)
    return int(value > z[-3]) - int(value < z[2])


def panel(returns, i):
    slices = {p: returns[p][i - 125 : i] for p in PRODUCTS if i >= start(p) + WARM}
    answer = {p: profile(seq) for p, seq in slices.items()}
    scores = {p: round(v["z20"] + v["z60"] + v["z120"], 7) for p, v in answer.items()}
    for p, v in answer.items():
        v["rank"] = ranked(scores[p], list(scores.values()))
        peers = PEERS[p]
        v.update(residual=None, peer=None)
        if not all(k in slices for k in peers):
            continue
        group = [sum(z) / len(peers) for z in zip(*(slices[k] for k in peers), strict=True)]
        v["residual"] = adjusted(slices[p], group)
        v["peer"] = round(sum(answer[k]["z20"] for k in peers) / len(peers), 7)
    return answer


def calm(f, d):
    """Veto a sharp late move against the direction, never use tomorrow's opening price."""
    return (
        f["hour"] * d >= -0.25 and f["q15"] * d >= -0.15 and (f["m1"] * d >= 0 or f["m5"] * d >= 0 or f["q15"] * d >= 0)
    )


def specific(p, f, group, m):
    a = group[p]
    prev = a["peer"]
    d = sign(a["z60"])
    u = sign(a["z20"])

    def move(q):
        return (q if q and calm(f, q) else 0, False)

    def fade(q):
        return (q if q and f["hour"] * q >= 0 and f["q15"] * q >= 0 else 0, True)

    if p == "DCE.pp":
        return move(d if prev is not None and d * prev > 0.7 and d * f["weekly"] > 0 and d * a["z5"] < 0.75 else 0)
    if p == "CZCE.CF":
        if m in (9, 10, 11, 12):
            return move(d if d * f["weekly"] > 0 and d * u > 0 and f["vol"] >= 1.0 else 0)
        return fade(-u if abs(a["z20"]) >= 0.8 and u * f["wpos"] > 0.45 else 0)
    if p == "DCE.c":
        edge = f["retake"] or -sign(f["channel"])
        return fade(
            edge
            if prev is not None and (f["retake"] or abs(f["channel"]) >= 0.5) and (a["z20"] - prev) * edge < 0
            else 0
        )
    if p == "SHFE.fu":
        return move(
            u if prev is not None and u * (a["z20"] - prev) > 0.7 and u * f["week"] > 0 and u * f["loc"] > 0 else 0
        )
    if p == "SHFE.au":
        return move(d if prev is not None and d * (a["z20"] - prev) > 0.5 and d * f["weekly"] > 0 else 0)
    if p == "SHFE.cu":
        return move(d if prev is not None and prev * d > 0 and u * d > 0 and f["oi"] > 0 else 0)
    if p == "DCE.lh":
        gap = a["z20"] - prev if prev is not None else 0
        return fade(-sign(gap) if abs(gap) > 1 and f["oi"] < 0 and f["loc"] * gap < 0 else 0)
    if p == "DCE.i":
        return move(d if d * a["z5"] < 0 and d * f["weekly"] > 0 and f["oi"] < 0 and d * f["loc"] >= 0 else 0)
    if p == "DCE.m":
        oil = group.get("DCE.y")
        return move(u if oil and u * (a["z20"] - oil["z20"]) > 0.9 and u * f["weekly"] > 0 and f["vol"] >= 0.8 else 0)
    if p == "DCE.y":
        fuel = group.get("SHFE.fu")
        meal = group.get("DCE.m")
        return move(
            u if fuel and meal and u * fuel["z20"] > 0 and u * (a["z20"] - meal["z20"]) > 0 and d * u > 0 else 0
        )
    raise ValueError("PRODUCT")


def signals(p, f, group, m):
    a = group[p]
    d = sign(a["z60"])
    rating = a["rank"]
    vol = regime(a["percentile"])
    z = a["residual"]
    trend = (
        d if min(d * a["z20"], d * a["z120"], d * f["weekly"]) > 0 and abs(a["z60"]) >= 0.5 and calm(f, d) else 0,
        False,
    )
    persist = (
        d if min(d * a["old"], d * a["mid"], d * a["z20"]) > 0 and d * f["level55"] > 0 and calm(f, d) else 0,
        False,
    )
    cross = (rating if rating * f["weekly"] > 0 and rating * a["z20"] > 0 and calm(f, rating) else 0, False)
    residual = (sign(z) if z is not None and abs(z) >= 1 and z * f["level24"] > 0 and calm(f, sign(z)) else 0, False)
    edge = f["retake"] or (-sign(f["wpos"]) if abs(f["wpos"]) >= 0.6 else 0)
    fade = (edge if edge * f["d3"] < 0 and edge * f["hour"] >= 0 and edge * f["q15"] > 0 else 0, True)
    wait = (0, False)
    result = dict(
        trend=trend,
        persist=persist,
        cross=cross,
        residual=residual,
        fade=fade,
        specific=specific(p, f, group, m),
        avoid=wait if vol == "turbulent" else trend,
        switch={"quiet": fade, "normal": trend, "turbulent": wait}[vol],
        follow={"quiet": fade, "normal": cross, "turbulent": trend}[vol],
        blend=trend if trend == cross else wait,
    )
    require(tuple(result) == IDEAS and all(q in (-1, 0, 1) for q, _ in result.values()), "VOTES")
    return result
