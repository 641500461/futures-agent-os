"""Fixed tests, chronological single-slot challengers and paired diagnostics. No fitting on past checks."""

from __future__ import annotations

from collections import Counter
from math import ceil, sqrt
from itertools import groupby
import numpy as np

from riskbase import HERE, NAMES, POOLS, read, require
from ledger import CASES, replay, half

RECENT = read(HERE / "protocol.json")["sample"]["recent"][0]
SPECS = read(HERE / "protocol.json")["checks"]
DRAWS = 20000
BLOCKS = (10, 20)


def sample(values, p, width, *, draws=DRAWS):
    """Sample entire contiguous blocks and truncate only the last one, using the registered rank."""
    n = len(values)
    require(width <= n and width > 0 and draws > 0, "SHORT_BOOTSTRAP")
    rng = np.random.default_rng(np.random.SeedSequence([20261223, list(NAMES).index(p), width]))
    v = np.array(values, dtype=np.int64)
    pre = np.r_[0, np.cumsum(np.r_[v, v[:width]])]
    count, remainder = divmod(n, width)
    blocks = pre[width : n + width] - pre[:n]
    partial = pre[remainder : n + remainder] - pre[:n]
    totals = np.empty(draws, dtype=np.int64)
    for j in range(0, draws, 500):
        m = min(500, draws - j)
        starts = rng.integers(n, size=(m, count + 1))
        totals[j : j + m] = blocks[starts[:, :-1]].sum(axis=1) + partial[starts[:, -1]]
    totals.sort()

    def bound(prob):
        return int(totals[ceil(draws * prob) - 1])

    return dict(
        block=width, draws=draws, low=bound(0.05 / len(NAMES)), low95=bound(0.05), below=int((totals <= 0).sum())
    )


def statistic(values):
    n = len(values)
    s = sum(values)
    v = n * sum(x * x for x in values) - s * s
    return s * sqrt(n / v) if v else 0.0


def measures(book):
    if book.broken:
        return {"complete": False, "at": book.broken, "net": None}
    daily = book.daily
    days = list(daily.values())
    trades = book.deals
    require(book.cash - book.start == sum(days) == sum(x.net for x in trades), "CASH_DISAGREES")
    total = book.cash - book.start
    positive = sum(max(0, x.net) for x in trades)
    negative = -sum(min(0, x.net) for x in trades)
    win = sorted((x.net for x in trades if x.net > 0), reverse=True)
    running = peak = dd = without = 0
    annual, halves, counts = Counter(), Counter(), Counter()
    for d, v in daily.items():
        annual[d[:4]] += v
        halves[half(d)] += v
        counts[half(d)] += 0
        running += v
        peak = max(peak, running)
        dd = max(dd, peak - running)
    used = set()
    close_dd = 0
    high = book.start
    for t in trades:
        used.add(t.date)
        counts[half(t.date)] += 1
        high = max(high, t.after)
        close_dd = max(close_dd, high - t.after)
    for is_idle, g in groupby(daily, key=lambda k: k not in used):
        if is_idle:
            without = max(without, len(list(g)))
    sums = [0]
    for v in days:
        sums.append(sums[-1] + v)
    rolling = [b - a for b, a in zip(sums[60:], sums)]
    return dict(
        complete=True,
        start=book.start,
        finish=book.cash,
        days=len(days),
        trades=len(trades),
        net=total,
        pct=round(100 * total / book.start, 7),
        dd=dd,
        close_dd=close_dd,
        gross=sum(t.gross for t in trades),
        fee=sum(t.fee for t in trades),
        slip=sum(t.slip for t in trades),
        adjustment=sum(t.adjustment for t in trades),
        wins=len(win),
        positive=positive,
        negative=negative,
        losses=sum(t.net < 0 for t in trades),
        winrate=round(100 * len(win) / len(trades), 4) if trades else None,
        factor=round(positive / negative, 5) if negative else None,
        score=round(statistic(days), 8),
        ex1=total - sum(win[:1]),
        ex3=total - sum(win[:3]),
        worst=min((x.net for x in trades), default=None),
        peak_margin=max((t.margin for t in trades), default=None),
        best=max((x.net for x in trades), default=None),
        breach=sum(x.net < -x.cap for x in trades),
        jump=sum(x.jump for x in trades),
        ambiguous=sum(x.both for x in trades),
        thin=sum(x.thin for x in trades),
        partial=sum(x.partial for x in trades),
        long=sum(x.side > 0 for x in trades),
        rolling60=len(rolling),
        positive60=sum(x > 0 for x in rolling),
        worst60=min(rolling, default=None),
        idle=without,
        annual=dict(annual),
        halves=dict(halves),
        counts=dict(counts),
        exits=dict(Counter(x.kind for x in trades)),
        stages=dict(book.stages),
    )


def health(seq):
    return dict(
        days=len(seq),
        first=seq[0].date,
        last=seq[-1].date,
        minutes=sum(x.minutes for x in seq),
        night=sum(x.night for x in seq),
        full=sum(x.full for x in seq),
        prior=sum(x.back is not None for x in seq),
        contracts=len({x.symbol for x in seq}),
        rolls=sum(x.symbol != y.symbol for x, y in zip(seq, seq[1:])),
        windows=sum(len(x.events) for x in seq),
    )


def judge(p, seq, paths):
    q = health(seq)
    values = {k: measures(b) for k, b in paths.items()}
    checks = {
        "full_paths": set(values) == set(CASES) and all(v["complete"] for v in values.values()),
        "coverage": q["days"] >= SPECS["minimum_days"]
        and q["full"] >= q["days"] * SPECS["full_day_ratio"]
        and q["prior"] >= q["days"] * SPECS["higher_ratio"],
    }
    b = values["base"]
    boots = []
    if b["complete"]:
        periods = list(b["halves"].values())
        checks.update(
            sample=b["trades"] >= SPECS["minimum_fills"]
            and min(b["counts"].values(), default=0) >= SPECS["min_fills_per_half"],
            halves=3 * sum(t > 0 for t in periods) >= len(periods) * 2 and len(periods) >= 2 and min(periods[-2:]) > 0,
            balanced=b["ex3"] > 0,
            risk=b["breach"] == 0,
            source=b["partial"] == 0,
        )
        checks.update(
            {
                k: values[k]["complete"] and values[k]["net"] > 0
                for k in ("base", "double", "stress", "later", "combined", "thin", "loose", "tight", "snapshot")
            }
        )
        checks["direction"] = values["reverse"]["complete"] and b["net"] > values["reverse"]["net"]
        if len(paths["base"].daily) >= max(BLOCKS):
            boots = [sample(list(paths["base"].daily.values()), p, w) for w in BLOCKS]
        checks["resampling"] = bool(boots and all(x["low"] > 0 for x in boots))
    return dict(
        health=q,
        metrics=values,
        bounds=boots,
        failed=[k for k, v in checks.items() if not v],
        passed=all(checks.values()),
    )


def previous(target, count=4):
    ordinal = int(target[:4]) * 2 + int(target[-1]) - 1
    return [f"{i // 2}H{i % 2 + 1}" for i in range(ordinal - count, ordinal)]


def shortlist(p, train, target):
    """Evaluate all three distinct slots on the last four halves. Missing history means hold cash."""
    window = previous(target)
    labels = Counter(half(row.date) for row in train)
    require(all(row.product == p and half(row.date) in window for row in train), "TRAIN_LEAK")
    info = dict(target=target, prior=window, counts=dict(labels), choice=None, arms={})
    if not train or min(labels[h] for h in window) < 90 or len(train) < 400:
        info["status"] = "insufficient"
        return info
    best = None
    for rule in POOLS[p]:
        train_cases = ("base", "stress", "later", "loose", "tight")
        blocks = {k: measures(replay(train, k, rule)) for k in train_cases}
        main = blocks["base"]
        record = dict(nets={k: v["net"] for k, v in blocks.items()})
        passed = {"complete": all(v["complete"] and not v["partial"] and not v["breach"] for v in blocks.values())}
        if passed["complete"]:
            passed.update(
                adequate=main["trades"] >= 20 and main["counts"][window[-1]] >= 3,
                persistent=sum(v > 0 for v in main["halves"].values()) >= 3 and main["halves"][window[-1]] > 0,
                positive=all(v["net"] > 0 for v in blocks.values()),
                robust=main["ex1"] > 0,
            )
            score = min(blocks[k]["score"] for k in ("base", "stress", "later"))
            record.update(score=score, ex1=main["ex1"], halves=main["halves"], fills=main["counts"])
            if all(passed.values()) and (best is None or score > best):
                best = score
                info["choice"] = rule
        record.update(failed=[k for k, v in passed.items() if not v])
        info["arms"][rule] = record
    info["status"] = "chosen" if best is not None else "cash"
    return info


def walk(p, seq):
    bucket = {key: list(rows) for key, rows in groupby(seq, key=lambda x: half(x.date))}
    review = []
    for h in bucket:
        train = [x for k in previous(h) for x in bucket.get(k, ())]
        choice = shortlist(p, train, h)
        if choice["status"] != "insufficient":
            review.append(choice)
    require(review, "NO_WALK_WINDOWS")
    selection = {v["target"]: v["choice"] for v in review}
    inspect = [row for row in seq if half(row.date) >= review[0]["target"]]
    require(set(selection) == {half(row.date) for row in inspect}, "INCOMPLETE_SEMESTERS")
    paths = {k: replay(inspect, k, assignment=selection) for k in ("base", "stress", "later")}
    group = {k: measures(q) for k, q in paths.items()}
    eligible = all(v["complete"] and not v["breach"] and not v["partial"] for v in group.values())
    if eligible:
        b = group["base"]
        eligible = (
            b["trades"] >= 30
            and b["net"] > 0
            and group["stress"]["net"] > 0
            and len(b["halves"]) >= 2
            and min(list(b["halves"].values())[-2:]) > 0
        )
    return dict(log=review, metrics=group, passed=eligible), paths
