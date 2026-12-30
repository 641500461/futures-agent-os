"""Fixed post-screen sensitivities on the same derived paths. Do not select from these results."""

from __future__ import annotations
import argparse
from types import SimpleNamespace as Box

from reg_rules import HERE, BOTH, YEARS, EXITS, SPECS, read, publish, require, src
from reg_book import COTTON, MODES, LONGS, STATES, OVERLAY, LAG, build, schedule, run, stats
from reg_states import OUT as STATE
from reg_eval import CASH, PERIOD
from reg_lots import METHODS, execute, resolve
from reg_scale import OUT as SCALES
from next_increment import aligned
from protect_labels import content

CUTOFF = HERE / "pp-holding.csv"
COTTON_CHECK = HERE / "cotton-paths.csv"
YEARS_OUT = HERE / "copper-years.csv"
RESULT = HERE / "sensitivity-result.json"
require(not read(HERE / "sensitivity.json")["promotion_eligible"], "NO_PROMOTION")


def states():
    ref = read(STATE)["2021"]
    rows = []
    summary = {}
    for c in (*BOTH, *LAG):
        all_states = ref[c]
        for tag, v in all_states.items():
            a, b = v["c05"]["yearly"], v["friday"]["yearly"]
            changes = {y: b[y] - a[y] for y in a}
            delta = sum(changes.values())
            require(delta == v["delta"], "FILL_YEAR")
            for y, value in changes.items():
                rows.append(
                    dict(group=tag, cost=c, year=y, original=a[y], friday=b[y], delta=value, without=delta - value)
                )
            summary.setdefault(tag, {})[c] = dict(
                delta=delta,
                years=changes,
                improved=sum(t > 0 for t in changes.values()),
                worse=sum(t < 0 for t in changes.values()),
                without_best=delta - max([0] + list(changes.values())),
                without_2025=delta - changes["2025"],
                best_year=max(changes, key=changes.get),
                worst_year=min(changes, key=changes.get),
                same=v["same_entry"],
                matched_ex1=v["matched_ex1"],
                count=v["matched"],
                dd_delta=v["friday"]["dd"] - v["c05"]["dd"],
            )
        for y in map(str, YEARS):
            for labels in STATES.values():
                require(sum(summary[k][c]["years"][y] for k in labels) == summary["all"][c]["years"][y], "DECOMPOSE")
    return rows, summary


def cotton(t, a, pace):
    out = []
    summary = {}
    for c in BOTH:
        clocks = {}
        outcomes = {}
        for root in COTTON:
            for suffix in MODES:
                k = root + suffix
                b = run(a, k, c)
                signature = tuple((s.i, s.month, s.risk, s.side) for s in t.groups[k])
                fills = tuple(
                    (o.signal.i, o.leg.start, o.leg.end, o.signal.month, o.signal.side, tuple(o.priced.pnl))
                    for o in b.orders
                )
                ref = run(a, root, c)
                delta = sum(b.net) - sum(ref.net)
                gross = b.metric["gross"] - ref.metric["gross"]
                saving = sum(ref.metric[v] - b.metric[v] for v in ("fee", "slip"))
                require(delta == gross + saving, "COST_SAVING")
                out.append(
                    dict(
                        account=k,
                        cost=c,
                        clock=clocks.setdefault(signature, k),
                        fills=outcomes.setdefault(fills, k),
                        trades=len(b.orders),
                        invalid=sum(o.leg.reason == "invalid" for o in b.orders),
                        gross_change=gross,
                        cost_saving=saving,
                        net_change=delta,
                        dd_change=b.metric["dd"] - ref.metric["dd"],
                        net=b.metric["net"],
                        outside_2022=b.metric["net"] - b.metric["annual"]["2022"],
                    )
                )
            pace.pace()
        u = [v for v in out if v["cost"] == c]
        summary[c] = dict(
            arms=len(u),
            schedules=len(clocks),
            different=len(outcomes),
            profitable=sum(r["net"] > 0 for r in u),
            distinct_positive=sum(r["net"] > 0 and r["fills"] == r["account"] for r in u),
        )
    return out, summary


def holding(t, case):
    """Substitute only the PP long path at its frozen alternative age. AV is immutable."""

    def shifted(k, paths):
        return {**paths, "base": paths[case]} if k[2] in LONGS else paths

    return Box(
        paths={k: shifted(k, g) for k, g in t.paths.items()},
        first_lot={k: shifted(k, g) for k, g in t.first_lot.items()},
    )


def shorter_or_longer(t, a, pace):
    results = []
    core = read(CASH)["accounts"]
    scales = read(SCALES)["accounts"]
    for y, label in PERIOD.items():
        av = run(a, "AV", "stress", y)
        for age in ("base", "shorter", "longer"):
            shifted = holding(t, age)
            require(all(shifted.paths[s.key] is t.paths[s.key] for s in t.groups["AV"]), "NO_AV_CHANGE")
            for root in LONGS:
                horizon = EXITS[SPECS[root]["style"]]["age"]
                for name in (root, OVERLAY[root]):
                    overlay = name != root
                    w = a[name, False]
                    for how in METHODS:
                        ref = core[name] if how == "unit" else scales[name + "." + how]
                        control = ref[label]["stress"]
                        b = execute(shifted, w, how, "stress", y)
                        observed = stats(b)
                        net = observed["net"]
                        if age == "base":
                            require(
                                all(observed[f] == control[f] for f in ("net", "dd", "ex1", "ex3", "trades", "annual")),
                                "BASELINE",
                            )
                        direct = 0
                        same = 0
                        changed = 0
                        for o in b.orders:
                            if o.signal.k == "AV":
                                continue
                            direct += o.priced.net
                            # Compare to the base exit on this alternative book's actual starts and size.
                            u, cash, _ = resolve(t, o.signal, "stress", o.quantity, how)
                            require(
                                u.start == o.leg.start
                                and (u.end >= o.leg.end if age == "shorter" else u.end <= o.leg.end),
                                "FIXED_FILL",
                            )
                            changed += int(u.end != o.leg.end)
                            same += o.priced.net - cash.net
                        delta = net - control["net"]
                        require(not (age == "base" and (same or delta or changed)), "SAME")
                        pair = aligned(av, b)[0] if overlay else {}
                        results.append(
                            dict(
                                restart=y,
                                account=name,
                                method=how,
                                clock=age,
                                horizon=horizon * {"shorter": 3, "base": 4, "longer": 5}[age] // 4,
                                trades=observed["trades"],
                                gross=b.metric["gross"],
                                fee=b.metric["fee"],
                                slip=b.metric["slip"],
                                net=net,
                                dd=observed["dd"],
                                ex1=observed["ex1"],
                                ex3=observed["ex3"],
                                safe=observed["safe"],
                                after_year=net - max(0, max(observed["annual"].values())),
                                changed=changed,
                                fixed_change=same,
                                rebooking=delta - same,
                                net_change=delta,
                                direct=direct,
                                versus_av=pair.get("delta"),
                                av_change=pair["delta"] - direct if overlay else None,
                                helped=pair.get("helped"),
                                on_losses=pair.get("on_losses"),
                            )
                        )
                pace.pace()
    require(len(results) == 3 * 3 * 8 * 2 * 4, "HOLD_CASES")
    return results


def evaluate(check=False):
    t = build()
    a = schedule(t)
    pace = src.Pacer()
    annual, cu = states()
    paths, cf = cotton(t, a, pace)
    pp = shorter_or_longer(t, a, pace)
    publish(CUTOFF, content(pp), check)
    publish(YEARS_OUT, content(annual), check)
    publish(COTTON_CHECK, content(paths), check)
    publish(RESULT, dict(copper=cu, cotton=cf, age_rows=len(pp), promotion_eligible=False), check)
    print("Attribution", len(annual), len(paths), len(pp), cf["stress"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
