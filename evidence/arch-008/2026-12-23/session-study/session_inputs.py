"""Use only the bars that ended by the decision. All feed arrays are transient."""

from __future__ import annotations
from datetime import date
from statistics import median
from session_source import CLOCKS, minute, require, PRODUCTS, grid
from panel import past, micro_lookup
from swing_features import week_key, crossing


def background(x, i, p):
    known = past(x, i, p, True)
    if isinstance(known, str):
        return known
    fields, den, close, prior, prev = known
    day = x.days[i]
    month = x.primary(i, p)
    old = micro_lookup().get((day, p, month))
    if not old:
        return "no_micro"
    anchor = date.fromisoformat(day).isocalendar()[:2]
    prevdays = [x.daily[p, month][minute(d)] for d in x.days[i - 61 : i]]
    weeks = {}
    for v in prevdays:
        k = week_key(v[0])
        if k < anchor:
            weeks.setdefault(k, []).append(v)
    done = list(weeks.values())[-1]
    return dict(
        den=den,
        close=close,
        prior=prior,
        step=grid(p, day),
        low=min(r[4] for r in done),
        high=max(r[3] for r in done),
        old=fields["hour"],
        old_v=fields["vw"],
        d3=fields["d3"],
        d5=fields["d5"],
        week=fields["week"],
        trend=fields["weekly"],
        eff=abs(fields["eff"]),
        rel=fields["rel"],
        m1=old["m1"],
        m5=old["m5"],
        month=int(day[5:7]),
    )


def typical(lookback, day, slot):
    # Leading activity for the SAME 15-minute period in the same delivery. No interpolation.
    cutoff = CLOCKS[slot]
    sample = []
    for d, quarters in lookback:
        require(d < day, "ACTIVITY_LEAK")
        t = quarters.get(minute(d, cutoff - 15))
        if t and t[6] > 0:
            sample.append(t[6])
    return median(sample) if len(sample) >= 3 else None


def features(day, slot, known, raw, reference):
    period = CLOCKS[slot]
    bound = minute(day, period)
    first = minute(day, 540)
    series = [v for v in raw if v[0] + 5 <= bound]
    cash = [v for v in series if v[0] >= first]
    require(
        [r[0] for r in cash]
        == [minute(day, t) for t in range(540, period, 5) if not (615 <= t < 630 or 690 <= t < 810)],
        "SLOT_GRID",
    )
    if not reference or min(row[6] for row in cash) <= 0:
        return None
    night = [r for r in series if r[0] < first and r[6] > 0]
    q = cash[-3:]
    history = cash[:-3]
    h1 = cash[:12] if slot else []
    am = [v for v in cash if v[0] < minute(day, 690)]
    af = cash[len(am) :]
    require((len(am), len(af)) == ((6, 0), (27, 3), (27, 12))[slot], "SESSION_SHAPE")
    c = known["close"]
    nc = night[-1][5] if night else c
    hi = known["high"]
    low = known["low"]
    past_oi = known["prior"][7]
    tick = known["step"]
    o = cash[0][2]
    last = cash[-1][5]
    first_close = cash[2][5]
    before = history[-1]
    am_close = am[-1][5]
    top = max(t[3] for t in q)
    bottom = min(t[4] for t in q)
    volume = sum(t[6] for t in q)

    def u(a):
        return round(14 * a / known["den"], 5)

    def v(rows):
        return sum(t[5] * t[6] for t in rows) / sum(t[6] for t in rows)

    def node(rows):
        return max(rows, key=lambda t: t[6])[5]

    def rejection(window, prior):
        if not window or not prior:
            return 0
        return crossing(
            min(t[4] for t in window),
            max(t[3] for t in window),
            last,
            min(t[4] for t in prior),
            max(t[3] for t in prior),
        )

    def fraction(value, base):
        return round(value / max(1, base), 6)

    context = {k: known[k] for k in ("old", "old_v", "d3", "d5", "week", "trend", "eff", "rel", "m1", "m5", "month")}
    z = dict(
        **context,
        gap=u(o - c),
        restart=u(o - nc),
        night=u(nc - c),
        late=u(nc - night[-12][2]) if len(night) >= 12 and night[-1][0] - night[-12][0] == 55 else 0,
        first=u(first_close - o),
        short=u(last - cash[-1][2]),
        q=u(last - q[0][2]),
        day=u(last - o),
        move=u(last - c),
        prior_v=u(last - v(history)),
        node=u(last - node(history)),
        centre=u(last - v(cash)),
        loc=fraction(2 * last - top - bottom, max(tick, top - bottom)),
        hot=fraction(volume, reference),
        flow=fraction(q[-1][7] - before[7], volume),
        load=fraction(q[-1][7] - past_oi, past_oi),
        hour=u(h1[-1][5] - o) if h1 else known["old"],
        am=u(am_close - o),
        am_v=u(am_close - v(am)),
        am_node=u(last - node(am)) if af else 0,
        am_oi=fraction(am[-1][7] - past_oi, past_oi),
        noon=u(last - am_close),
        reopen=u(af[0][2] - am_close) if af else 0,
        af=u(last - af[0][2]) if af else 0,
        af_v=u(v(af) - v(am)) if af else 0,
        af_oi=fraction(cash[-1][7] - am[-1][7], am[-1][7]) if af else 0,
        am_hit=rejection(af, am),
        ng_hit=rejection(af, night),
        wk_hit=crossing(min(t[4] for t in af), max(t[3] for t in af), last, low, hi) if af else 0,
        wdist=fraction(2 * last - hi - low, max(tick, hi - low)),
    )
    return z, (last, bottom, top)


def eligible(x, i, raw, baseline):
    d = x.days[i]
    slots = [{} for _ in CLOCKS]
    bounds = {}
    reasons = {}
    for p in PRODUCTS:
        s = x.primary(i, p)
        if not s:
            continue
        state = background(x, i, p)
        if isinstance(state, str):
            reasons[p] = state
            continue
        last_five = [(v, baseline[p, s]) for v in x.days[i - 5 : i]]
        for slot in range(len(CLOCKS)):
            item = features(d, slot, state, raw[i, p, s], typical(last_five, d, slot))
            if item:
                slots[slot][p], bounds[p, slot] = item
        reasons[p] = "ready" if all(p in v for v in slots) else "thin_clock"
    return slots, bounds, reasons
