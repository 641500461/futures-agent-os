"""Build one ephemeral panel from native K lines. No native prices or volumes on disk."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from statistics import pstdev, fmean

from market_scope import PRODUCTS, COUNT, FIRST, SWING, grid, minute, next_month, prior, require, src, read
from swing_features import indicators, crossing
from swing_tape import labels


@dataclass
class Panel:
    days: tuple
    front: dict
    lo: int
    hi: int
    final: set
    width: dict = field(default_factory=dict)
    bars: dict = field(default_factory=dict)
    daily: dict = field(default_factory=dict)
    prior_bars: dict = field(default_factory=dict)
    stats: dict = field(default_factory=lambda: {p: Counter() for p in PRODUCTS})

    def primary(self, i, p):
        return self.front[self.days[i]].get(p, "")

    def codes(self, i, p):
        d = self.days[i]
        front = self.primary(i, p)
        return () if not front else (front, next_month(p, front, d))

    def bounds(self):
        require(self.days == tuple(sorted(set(self.days))) and self.days[0] >= FIRST, "DATE_SEQUENCE")
        require(0 <= self.lo < self.hi <= len(self.days) and all(d in self.front for d in self.days), "WINDOW_SHAPE")
        return self.days[self.lo], self.days[self.hi - 1], self.days[-1]

    def keys(self):
        # The old contract may be needed for a roll, but never use future month choices to form inputs.
        m = defaultdict(set)
        for p in PRODUCTS:
            for i in range(self.lo, self.hi):
                for s in self.codes(i, p):
                    m[p, s].add(i)
                if i > self.lo and self.primary(i - 1, p) != self.primary(i, p):
                    for s in self.codes(i - 1, p):
                        m[p, s].add(i)
            for i in range(self.hi, len(self.days)):
                for s in self.codes(i - 1, p):
                    m[p, s].add(i)
                if self.primary(i - 1, p) != self.primary(i, p):
                    break
        return m

    def record(self, p, s, active, days_data, quarters):
        stamps = quarters[:, 0]
        daily = {int(r[0]): r for r in days_data.tolist()}
        self.daily[p, s] = daily
        stat = self.stats[p]
        stat["contracts"] += 1
        for i in sorted(active):
            d = self.days[i]
            is_front = s == self.primary(i, p)
            prev = self.days[i - 1] if i else None
            count = self.width.get((i, p))
            if not count:
                # Weekly data may have no night before a public holiday. The day grid is mandatory.
                require(prev is not None, "NO_CALENDAR_WIDTH")
                a = minute(prev, 1260)
                first = int(stamps.searchsorted(a))
                count = COUNT.get(p, 23) * 15 if first < len(stamps) and int(stamps[first]) == a else 225
                self.width[i, p] = count
            if is_front and prev and self.primary(i - 1, p) == s and i < self.hi:
                older = minute(prev)
                self.prior_bars[i, p, s] = quarters[
                    stamps.searchsorted(older + 540) : stamps.searchsorted(older + 900)
                ].tolist()
            ticks = labels(d, count, prev)
            a = int(stamps.searchsorted(ticks[0]))
            b = int(stamps.searchsorted(ticks[-1] + 15))
            rows = quarters[a:b].tolist()
            basis = daily.get(minute(d))
            valid = [r for r in rows if r[6]]
            if [r[0] for r in rows] != list(ticks) or not basis or not valid:
                if is_front:
                    src.log("front_gap", p, s, d, len(rows), len(ticks))
                    raise ValueError("FRONT_INCOMPLETE")
                stat["unavailable_session"] += 1
                continue
            unit = grid(p, d)
            require(all(x % unit == 0 for r in valid for x in r[2:6]), "SESSION_PRICE_GRID")
            facts = [
                valid[0][2],
                max(r[3] for r in valid),
                min(r[4] for r in valid),
                valid[-1][5],
                sum(r[6] for r in valid),
                rows[-1][7],
            ]
            if facts != basis[2:]:
                src.log("native_check", p, s, d, [a == b for a, b in zip(facts, basis[2:], strict=True)])
                raise ValueError("SESSION_MISMATCH")
            self.bars[i, p, s] = rows
            if self.lo <= i < self.hi and s in self.codes(i, p):
                prefix = "main" if is_front else "later"
                stat[prefix + "_days"] += 1
                stat[prefix + "_bars"] += len(rows)
                stat[prefix + "_empty"] += sum(r[6] == 0 for r in rows)
            else:
                stat["exit_check"] += 1

    def load(self, api, pace):
        first, finish, end = self.bounds()
        keys = self.keys()
        src.log("window", first, finish, end, "codes", len(keys))
        src.specs(api, {s: p for p, s in keys})
        pace.pace()

        # Every primary delivery first. This derives the new sessions' widths once, including roll dates.
        def order(key):
            p, s = key
            return (not any(self.primary(i, p) == s for i in keys[key]), min(keys[key]), p, s)

        for p, s in sorted(keys, key=order):
            active = keys[p, s]
            left = min(active)
            k = len(self.days) - left
            upper = minute(end, 901)
            n = (k + 4) * COUNT.get(p, 23)
            require(n <= 10000, "TOO_LARGE")
            start = minute(self.days[max(left - 61, 0)])
            qstart = minute(self.days[max(left - 2, 0)])
            try:
                d = src.bars(api.get_kline_serial(s, 86400, data_length=k + 66), start, upper, 86400)
                rows = src.bars(api.get_kline_serial(s, 900, data_length=n), qstart, upper, 900)
                self.record(p, s, active, d, rows)
            except Exception:
                src.log("contract_check", p, s)
                raise
            pace.pace()
        for p in PRODUCTS:
            require(
                self.stats[p]["main_days"] == sum(bool(self.primary(i, p)) for i in range(self.lo, self.hi)),
                "DAY_COUNT",
            )
        return self


def batches():
    days, _ = prior.dates()
    intervals = []
    for y in prior.YEARS:
        ids = [i for i, d in enumerate(days) if d.startswith(str(y))]
        count = prior.ceil(len(ids), 84)
        for k in range(count):
            lo = ids[0] + len(ids) * k // count
            hi = ids[0] + len(ids) * (k + 1) // count
            intervals.append((lo, hi, min(ids[-1] + 1, hi + 15), ids[-1]))
    require([j for lo, hi, _, _ in intervals for j in range(lo, hi)] == list(range(len(days))), "CHUNK_GAP")
    return intervals


def archive(n):
    lo, hi, k, last = batches()[n]
    days, key = prior.dates()
    front = {d: {p: key[p][d][0] for p in PRODUCTS if d in key[p]} for d in days[:k]}
    width = {(i, p): key[p][d][1] for i, d in enumerate(days[:k]) for p in PRODUCTS if d in key[p]}
    return Panel(days[:k], front, lo, hi, {last}, width)


@lru_cache(maxsize=1)
def micro_lookup():
    out = {}
    for p in PRODUCTS:
        for d, s, f, _, _ in read(SWING / "tapes" / (p + ".json.gz")):
            if f is not None:
                out[d, p, s] = {k: f[k] for k in ("d3", "weekly", "channel", "m1", "m5")}
    return out


def morning(rows, day):
    return [r for r in rows if minute(day, 540) <= r[0] < minute(day, 600)]


def before_decision(rows, day):
    # Nothing at 10:00 or later may enter a vote or an initial risk calculation.
    return [r for r in rows if r[0] < minute(day, 600)]


def curve(x, i, p, near, far, unit):
    d = x.days[i]
    if (i, p, far) not in x.bars:
        return {}
    earlier = [minute(t) for t in x.days[i - 10 : i]]
    left, right = x.daily[p, near], x.daily[p, far]
    a = morning(x.bars[i, p, near], d)
    b = morning(x.bars[i, p, far], d)
    if len(b) != 4 or min(v[6] for v in b) < 1 or any(t not in right or right[t][6] <= 0 for t in earlier):
        return {}
    values = [left[t][5] - right[t][5] for t in earlier]
    current = a[-1][5] - b[-1][5]

    def change(rows, series):
        oi = series[earlier[-1]][7]
        return (rows[-1][7] - oi) / max(1, oi)

    return dict(
        z=round((current - fmean(values)) / max(unit, pstdev(values)), 4),
        curve_move=current - (a[0][2] - b[0][2]),
        migration=round(change(a, left) - change(b, right), 6),
    )


def past(x, i, p, local):
    d = x.days[i]
    near, far = x.codes(i, p)
    if i < 62 or x.primary(i - 62, p) == "":
        return "warm"
    if x.primary(i - 1, p) != near:
        return "roll"
    if i in x.final:
        return "end"
    data = x.daily[p, near]
    hist = [data.get(minute(day)) for day in x.days[i - 61 : i]]
    if not all(hist):
        return "missing_daily"
    prev = x.prior_bars[i, p, near]
    if len(prev) != 15 or min(r[6] for r in prev[-4:]) < 1:
        return "thin_prior"
    inputs = micro_lookup().get((d, p, near)) if local else None
    fields, den, close = indicators(d, hist, prev[-6:], (0, 0))
    if inputs:
        require(all(inputs[k] == fields[k] for k in ("d3", "weekly", "channel")), "HISTORY_DRIFT")
    fields.pop("m1")
    fields.pop("m5")
    return fields, den, close, hist[-1], prev


def asof(x, i, p, old):
    fields, den, c, hist, prev = old
    d = x.days[i]
    near, far = x.codes(i, p)
    bars = before_decision(x.bars[i, p, near], d)
    a = morning(bars, d)
    require([r[0] for r in a] == [minute(d, u) for u in (540, 555, 570, 585)], "AM_SHAPE")
    if min(b[6] for b in a) < 1:
        return None
    night = bars[:-4]
    if night and (len(night) < 4 or not all(b[6] for b in night[-4:])):
        return None
    op, cl, hi, lo = a[0][2], a[-1][5], max(t[3] for t in a), min(t[4] for t in a)
    yhi, ylo = hist[3], hist[4]
    nc = night[-1][5] if night else c

    def units(delta):
        return round(14 * delta / den, 4)

    return dict(
        **fields,
        jump=units(op - c),
        reopen=units(op - nc),
        night=units(nc - c),
        late=units(nc - night[-4][2]) if night else 0,
        overnight_reject=crossing(min(t[4] for t in night), max(t[3] for t in night), nc, ylo, yhi) if night else 0,
        am=units(cl - op),
        q=units(cl - a[-1][2]),
        am_net=units(cl - c),
        place=round((2 * cl - lo - hi) / max(hi - lo, 1), 4),
        escape=int(cl > yhi) - int(cl < ylo),
        reject=crossing(lo, hi, cl, ylo, yhi),
        build=round((a[-1][7] - hist[7]) / max(1, hist[7]), 6),
        turn=round(sum(t[6] for t in a) / max(1, sum(t[6] for t in prev[:4])), 4),
        **curve(x, i, p, near, far, grid(p, d)),
    )
