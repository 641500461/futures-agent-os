"""Apply fixed signals to a panel. Outcome paths are inert until selected by the account."""

from __future__ import annotations

from market_scope import PRODUCTS, require, src
from panel import past, asof, micro_lookup
from specialized_rules import studies, direction
from contracts import setup, project
from swing_rules import proposes

HISTORICAL = ("base", "delay", "shorter", "longer", "reverse", "flat")
FORWARD = ("base", "delay")


def simulate(x, i, p, study, sign, history, variants, local):
    k = setup(x, i, p, study, sign, history)
    paths = {}
    for name in variants:
        use = setup(x, i, p, study, -sign, history) if name == "reverse" else k
        age = study.days * {"shorter": 3, "longer": 5}.get(name, 4) // 4
        try:
            result = project(x, i, use, age, int(name == "delay"), name == "flat")
        except ValueError as exc:
            if not local or str(exc) not in ("MISSING_COMMON_MARK", "MISSING_CLOCK_EXIT"):
                raise
            result = "unresolved"
        if isinstance(result, dict) and local:
            require(result["reason"] != "open", "INSUFFICIENT_HORIZON")
        paths[name] = result
    out = dict(side=sign, months=k.symbols, products=k.products, risk=k.risk, reserve=k.reserve, paths=paths)
    if "reverse" in variants:
        r = setup(x, i, p, study, -sign, history)
        out.update(reverse_risk=r.risk, reverse_reserve=r.reserve)
    if local:
        prev = micro_lookup().get((x.days[i], p, k.symbols[0]))
        out["micro"] = None if not prev else [sign * prior_sign(prev[v]) for v in ("m1", "m5")]
    return out


def prior_sign(a):
    return int(a > 0) - int(a < 0)


def observation(x, i, local):
    day = x.days[i]
    month = int(day[5:7])
    histories = {p: past(x, i, p, local) for p in PRODUCTS if x.primary(i, p)}
    fields = {p: asof(x, i, p, h) for p, h in histories.items() if not isinstance(h, str)}
    events = {}
    for p, h in histories.items():
        stat = x.stats[p]
        events[p] = {}
        if isinstance(h, str):
            stat[h] += 1
            continue
        r = fields[p]
        if r is None:
            stat["thin_am"] += 1
        else:
            stat["ready"] += 1
            if "z" in r:
                stat["curve_ready"] += 1
        for study in studies(p, True):
            if study.kind == "prior":
                # These archived signals are computed entirely before the next session opens.
                votes = [side for side in (1, -1) if proposes(study.key, h[0], side)]
                require(len(votes) < 2, "PRIOR_BOTH")
                side = votes[0] if votes else 0
            elif r is not None:
                side = direction(study, r, fields.get(study.peer), month)
            else:
                side = None
            if side is None:
                continue
            events[p][study.key] = (
                simulate(x, i, p, study, side, h, HISTORICAL if local else FORWARD, local) if side else 0
            )
    return dict(day=day, events=events)


def projections(x, pace, local):
    series = []
    for i in range(x.lo, x.hi):
        try:
            series.append(observation(x, i, local))
        except Exception:
            src.log("entry_fault", x.days[i])
            raise
        if (i - x.lo) % 5 == 0:
            pace.pace()
    for stat in x.stats.values():
        require(
            stat["main_days"]
            == sum(stat[k] for k in ("warm", "roll", "end", "missing_daily", "thin_prior", "ready", "thin_am")),
            "OBSERVATIONS",
        )
    return dict(first=x.days[x.lo], last=x.days[x.hi - 1], coverage=x.stats, series=series)
