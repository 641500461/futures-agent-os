"""Recompute the frozen sample, selection and dependence-aware screens from derived receipts."""

from __future__ import annotations

from collections import Counter
import argparse
import numpy as np

from market_scope import HERE, PRODUCTS, read, publish, require, src, prior
from cashbook import CASES, operate
from specialized_rules import studies, CONTROLS
from specialized_inputs import signature
from panel import batches
from swing_statistics import screening, DRAWS, WIDTHS
from swing_book import operate as old_operate, summary as old_summary, decode

TARGET = HERE / "results.json.gz"
SAMPLES = 140
PAST_AND_CURRENT = 500
WALK = "walk"


def archive_series():
    manifest = read(HERE / "collection.json")
    require(manifest["lineage"] == signature(), "INPUT_DRIFT")
    days, front = prior.dates()
    data = []
    stats = {p: Counter() for p in PRODUCTS}
    require(len(manifest["windows"]) == len(batches()), "WINDOW_COUNT")
    for n, (lo, hi, _, _) in enumerate(batches()):
        part = read(HERE / "receipts" / f"{n:02}.json.gz")
        recorded = manifest["windows"][n]
        require(part["coverage"] == recorded["coverage"] and recorded["index"] == n, "RECEIPT_DRIFT")
        require([r["day"] for r in part["series"]] == list(days[lo:hi]), "SESSION_DRIFT")
        for p in PRODUCTS:
            stats[p].update(part["coverage"][p])
        data.extend(part["series"])
    for p in PRODUCTS:
        require(stats[p]["main_days"] == len(front[p]), "INCOMPLETE_MAIN")
        require(stats[p]["main_bars"] == sum(u // 15 for _, u in front[p].values()), "BAR_COUNT")
        require(stats[p]["curve_ready"] <= stats[p]["ready"] <= stats[p]["main_days"], "COVERAGE")
    return data, stats


def audit_events(data):
    months = set()
    far = set()
    counters = Counter()
    for i, row in enumerate(data):
        day = row["day"]
        for p, signals in row["events"].items():
            symbol = prior.lots(p, day)[0]
            require(symbol, "NO_CONTRACT")
            months.add(symbol)
            from market_scope import next_month

            later = next_month(p, symbol, day)
            far.add(later)
            for study in studies(p, True):
                k = study.key
                rec = signals.get(k)
                if not rec:
                    continue
                counters["votes"] += 1
                expected = [p]
                contracts = [symbol]
                if study.kind == "curve":
                    expected.append(p)
                    contracts.append(later)
                elif study.kind == "pair":
                    expected.append(study.peer)
                    contracts.append(prior.lots(study.peer, day)[0])
                require(expected == rec["products"] and contracts == rec["months"], "CONTRACT_PAIR")
                require(rec["side"] in (-1, 1) and min(rec["risk"], rec["reserve"]) > 0, "TERMS")
                for scenario, result in rec["paths"].items():
                    counters["paths"] += 1
                    if isinstance(result, str):
                        require(result in ("empty", "band", "unresolved"), "OUTCOME_CODE")
                        counters[result] += 1
                        continue
                    require(len(result["costs"]) == len(expected) == len(result["marks"][0]), "LEG_COUNT")
                    hold = len(result["marks"])
                    require(
                        data[i + hold - 1]["day"] == result["through"] and day[:4] == result["through"][:4], "PATH_END"
                    )
                    if scenario == "flat":
                        require(hold == 1, "INTRADAY_ONLY")
                    for j in range(i, i + hold - 1):
                        for a, z in zip(expected, contracts, strict=True):
                            if z != later:
                                require(prior.lots(a, data[j]["day"])[0] == z, "SYNTHETIC_ROLL")
                    if study.kind != "prior":
                        from market_scope import minute

                        require(result["start"] == minute(day, 645 if scenario == "delay" else 630), "SIGNAL_LATENCY")
                    counters["complete"] += 1
    return dict(counters, primary_months=len(months), deferred_months=len(far), unique_months=len(months | far))


def quantiles(values, width, seed, draws=DRAWS):
    """Circular moving blocks. Preserve idle days. Truncate the last block to the exact sample size."""
    a = np.array(values, dtype=np.int64)
    n = len(a)
    require(n >= width > 0 and draws >= 20, "BOOTSTRAP")
    rolling = np.r_[0, np.cumsum(np.r_[a, a[:width]])]
    m, last = divmod(n, width)
    full = rolling[width : width + n] - rolling[:n]
    tail = rolling[last : last + n] - rolling[:n]
    out = np.empty(draws, dtype=np.int64)
    sample = np.random.default_rng(np.random.SeedSequence(seed))
    for lo in range(0, draws, 500):
        k = min(500, draws - lo)
        starts = sample.integers(n, size=(k, m + 1))
        out[lo : lo + k] = full[starts[:, :-1]].sum(axis=1) + tail[starts[:, -1]]
    out.sort()

    def q(count):
        return int(out[prior.ceil(draws, 20 * count) - 1])

    return dict(
        width=width,
        draws=draws,
        low=q(1),
        corrected=q(SAMPLES),
        joint=q(PAST_AND_CURRENT),
        below=int(np.count_nonzero(out <= 0)),
    )


def screen(p, scope, key, books, do_bounds=True):
    metrics = {k: v.metric for k, v in books.items()}
    bounds = []
    if do_bounds and metrics["base"]["net"] > 0 and not metrics["base"]["incomplete"]:
        tags = [s.key for s in studies(p)]
        seed = [20261223, 707, PRODUCTS.index(p), tags.index(key), prior.SCOPES.index(scope)]
        bounds = [quantiles(books["base"].net, w, seed + [w]) for w in WIDTHS]
    result = screening(metrics, scope, "fixed", bounds)
    if any(m["incomplete"] for case, m in metrics.items() if case != "flat"):
        result["failed"].append("incomplete")
        result.update(pre=False, nominal=False, family=False, strong=False)
    return dict(metrics=metrics, test=result, bounds=bounds)


def choose(earlier, p, year):
    require(
        earlier and int(earlier[-1]["day"][:4]) == year - 1 and all(int(d["day"][:4]) < year for d in earlier),
        "LOOKAHEAD",
    )
    candidates = {}
    for study in studies(p):
        base = operate(earlier, p, study.key).metric
        stress = operate(earlier, p, study.key, case="stress").metric
        ok = (
            base["trades"] >= 10
            and min(base["counts"].values()) >= 2
            and base["ex3"] > 0
            and all(
                a["net"] > 0 and not any(a[k] for k in ("breach", "over_cap", "incomplete", "margin_call"))
                for a in (base, stress)
            )
        )
        candidates[study.key] = dict(
            ok=ok, trades=base["trades"], net=base["net"], stress=stress["net"], ex3=base["ex3"]
        )
    winner = min(
        (k for k, v in candidates.items() if v["ok"]), key=lambda k: (-candidates[k]["stress"], k), default=None
    )
    return dict(candidates=candidates, choice=winner, latest=earlier[-1]["day"])


def yearly(data, p):
    training = {}
    for year in prior.YEARS[2:]:
        prior_data = [r for r in data if r["day"][:4] < str(year)]
        training[str(year)] = choose(prior_data, p, year)
    choices = {y: v["choice"] for y, v in training.items()}
    evaluation = [r for r in data if r["day"] >= "2023"]
    values = {case: operate(evaluation, p, choices, case=case).metric for case in CASES}
    return dict(training=training, policy=choices, metrics=values)


def references(data):
    """Lockstep with the two historical engines, including every dated fill, not only the final net."""
    result = {}
    for p, control in CONTROLS.items():
        k = control.key
        frames = [decode(p, r) for r in read(prior.HERE / "tapes" / (p + ".json.gz"))]
        old_days = {r.date for r in frames if r.ready}
        aligned = []
        for row in data:
            if row["day"] in old_days or k not in row["events"].get(p, {}):
                aligned.append(row)
            else:
                aligned.append(dict(day=row["day"], events={}))
        rows = {}
        for case in prior.CASES:
            saved = old_operate(p, frames, k, "budget", case)
            new = operate(aligned, p, k, case=case)
            raw = operate(data, p, k, case=case)
            a = old_summary(saved)
            require(new.net == saved.net and new.metric["net"] == a["net"], "REFERENCE_PNL")
            require(len(new.orders) == len(saved.orders) and raw.net == new.net, "REFERENCE_SIZE")
            for before, after in zip(saved.orders, new.orders, strict=True):
                require(
                    before.priced == after.priced
                    and before.leg.reason == after.leg.reason
                    and (before.begin, before.end, before.cap, before.risk, before.side, before.month)
                    == (after.begin, after.end, after.cap, after.risk, after.side, after.months[0]),
                    "REFERENCE_DETAIL",
                )
            rows[case] = raw.metric
        result[p] = dict(key=k, metrics=rows)
    return result


def evaluate(check=False):
    pace = src.Pacer()
    data, counts = archive_series()
    audit = audit_events(data)
    controls = references(data)
    table = {}
    walk = {}
    for p in PRODUCTS:
        table[p] = {}
        for scope in prior.SCOPES:
            by_rule = {}
            for study in studies(p):
                books = {v: operate(data, p, study.key, scope, v) for v in CASES}
                by_rule[study.key] = screen(p, scope, study.key, books)
                pace.pace()
            table[p][scope] = by_rule
        walk[p] = yearly(data, p)
        src.log("assessed", p)
    out = dict(coverage=counts, counts=audit, controls=controls, fixed=table, walk=walk)
    publish(TARGET, out, check)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    evaluate(parser.parse_args().check)
