"""Attribution conditional on actual entries. Never used to select or deploy a strategy."""

from __future__ import annotations
from collections import Counter
from types import SimpleNamespace
import argparse
from market_scope import PRODUCTS, HERE, read, publish, src, require
from specialized_eval import TARGET, archive_series
from cashbook import price, operate
from specialized_rules import studies
from subbar_compare import revised
from swing_statistics import TRADE_CASES

DEST = HERE / "opportunities.json.gz"


def retry(rows):
    """Second chance only after a matching failure, under the original risk, direction and price band."""
    out = []
    for row in rows:
        d = row["day"]
        values = {}
        for p, entries in row["events"].items():
            values[p] = {}
            for name, v in entries.items():
                if not v:
                    values[p][name] = v
                    continue
                initial = v["paths"]["base"]
                retryable = isinstance(initial, str) and initial in ("band", "empty")
                values[p][name] = {**v, "paths": {"base": v["paths"]["delay"] if retryable else initial}}
        out.append(dict(day=d, events=values))
    return out


def second_attempt(normal, alternative, p, k):
    res = {}
    for scenario in ("base", "stress"):
        a = operate(normal, p, k, case=scenario)
        b = operate(alternative, p, k, case=scenario)
        m = b.metric
        entries = {r.begin for r in a.orders}
        remaining = {r.begin for r in b.orders}
        extra = [t for t in b.orders if isinstance(normal[t.begin]["events"][p][k]["paths"]["base"], str)]
        res[scenario] = dict(
            trades=m["trades"],
            net=m["net"],
            breach=m["breach"],
            incomplete=m["incomplete"],
            retried=len(extra),
            retry_net=sum(t.priced.net for t in extra),
            displaced=len(entries - remaining),
            dd=m["dd"],
        )
    return res


def attribute(series, p, k):
    a = operate(series, p, k)
    signals = sum(bool(r["events"].get(p, {}).get(k)) for r in series)
    blocked = a.stages
    seen = sum(blocked[v] for v in ("trades", "budget", "capital", "band", "empty", "unresolved"))
    held = sum(bool(series[j]["events"].get(p, {}).get(k)) for t in a.orders for j in range(t.begin + 1, t.end + 1))
    require(a.incomplete or seen + held == signals, "SIGNAL_COUNT")
    same = wave = missed = longer = advantage = 0
    micro = {name: Counter() for name in ("align", "mixed", "against", "missing")}
    for t in a.orders:
        r = series[t.begin]["events"][p][k]
        m = t.micro
        status = "missing" if m is None else "align" if min(m) > 0 else "against" if max(m) < 0 else "mixed"
        micro[status]["trades"] += 1
        micro[status]["net"] += t.priced.net
        flat = r["paths"]["flat"]
        if isinstance(flat, str):
            require(flat == "unresolved", "FLAT_OPENING")
            missed += 1
            continue
        require(flat["start"] == t.leg.start and len(flat["marks"]) == 1, "SAME_ENTRY")
        day = price(SimpleNamespace(**flat), "base").net
        same += day
        wave += t.priced.net
        longer += t.end > t.begin
        advantage += t.priced.net > day
    require(sum(v["net"] for v in micro.values()) == a.metric["net"], "MICRO_CASH")
    return dict(
        signals=signals,
        while_held=held,
        actionable=seen,
        stages=blocked,
        matched=len(a.orders) - missed,
        day=same,
        hold=wave,
        diff=wave - same,
        benefit=advantage,
        overnight=longer,
        unresolved=missed,
        micro=micro,
    )


def rank(values):
    active = [k for k, q in values.items() if q["metrics"]["base"]["trades"] and not q["metrics"]["base"]["incomplete"]]
    positive = [k for k in active if values[k]["metrics"]["base"]["net"] > 0]

    def weight(k):
        entry = values[k]
        m = entry["metrics"]
        a = entry["test"]
        return (-int(a["strong"]), -int(a["pre"]), -min(m[c]["net"] for c in TRADE_CASES), -m["base"]["net"], k)

    if positive:
        return min(positive, key=weight)
    return min(active, key=lambda k: (-values[k]["metrics"]["base"]["net"], k), default=None)


def run(check=False):
    series, _ = archive_series()
    finer = revised(series, read(HERE / "subbar-edits.json.gz"))
    retry_main, retry_fine = retry(series), retry(finer)
    reports = read(TARGET)
    out = {}
    pace = src.Pacer()
    for p in PRODUCTS:
        rows = {}
        for study in studies(p):
            k = study.key
            rows[k] = dict(
                account=attribute(series, p, k),
                retry=second_attempt(series, retry_main, p, k),
                five_retry=second_attempt(finer, retry_fine, p, k),
            )
            pace.pace()
        out[p] = dict(display=rank(reports["fixed"][p]["budget"]), rules=rows)
    publish(DEST, out, check)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
