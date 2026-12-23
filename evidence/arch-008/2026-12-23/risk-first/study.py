"""Offline, chronological study with only in-scope warm-up and independent starting cash."""

from __future__ import annotations
from collections import Counter
from datetime import datetime, UTC
from dataclasses import dataclass, field
from itertools import groupby
import argparse
import json
import gzip

from riskbase import POOLS, HERE, read, require, src
import harvest
from harvest import verify_sample
from pathlib import Path
import inspector
from assessment import RECENT, judge, walk, measures
from ledger import CASES, load, shared, replay


def archive(group):
    return HERE / f"{group}.events.json.gz"


def output(group):
    return HERE / f"{group}.evaluation.json.gz"


def lock(group):
    return HERE / f"{group}.lock.json"


def packed(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def frozen(path, value):
    require(not path.exists(), "FROZEN_OUTPUT_EXISTS")
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    path.write_bytes(gzip.compress((text + "\n").encode(), mtime=0))


def decomposition(base, raw):
    """Compare same-dated opportunities; substitutions cannot be counted as simple vetoes."""
    if base.broken or raw.broken:
        return None
    pairs = Counter()
    a = {t.date: t for t in base.deals}
    b = {t.date: t for t in raw.deals}
    require(len(a) == len(base.deals) and len(b) == len(raw.deals), "MULTIPLE_OPENS")
    for day in sorted(a.keys() | b.keys()):
        x = a.get(day)
        y = b.get(day)
        if x and y:
            label = "same" if (x.code, x.side) == (y.code, y.side) else "swapped"
        elif x:
            label = "added"
        else:
            label = "avoided"
            pairs["avoided_wins"] += int(y.net > 0)
            pairs["avoided_losses"] += int(y.net < 0)
        pairs[label] += 1
        pairs[label + "_base"] += x.net if x else 0
        pairs[label + "_raw"] += y.net if y else 0
        pairs[label + "_effect"] += (x.net if x else 0) - (y.net if y else 0)
    pairs["effect"] = sum(pairs[k + "_effect"] for k in ("same", "swapped", "added", "avoided"))
    require(pairs["effect"] == sum(base.daily.values()) - sum(raw.daily.values()), "DISAGREE_PAIRS")
    return dict(pairs)


def breakdown(book):
    if book.broken:
        return None
    result = {}
    for axis in ("trend", "volatility", "side", "kind", "code"):

        def key(x):
            return str(getattr(x, axis))

        parts = {}
        for k, g in groupby(sorted(book.deals, key=key), key=key):
            legs = list(g)
            parts[k] = dict(n=len(legs), net=sum(x.net for x in legs), wins=sum(x.net > 0 for x in legs))
        require(sum(v["net"] for v in parts.values()) == sum(book.daily.values()), "DISAGREE_SLICE")
        result[axis] = parts
    return result


def overview(p, seq, paths):
    info = judge(p, seq, paths)
    base = paths["base"]
    info.update(
        pairs=decomposition(base, paths["unfiltered"]),
        mix=breakdown(base),
        stages={k: dict(base.slots.get((p, k), {})) for k in POOLS[p]},
    )
    return info


@dataclass
class Research:
    products: dict = field(default_factory=dict)
    audit: Counter = field(default_factory=Counter)
    books: dict = field(default_factory=dict)
    joint: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)

    def public(self):
        return dict(products=self.products, audit=dict(self.audit), joint=self.joint, changes=self.changes)


def compute(group, table, *, with_walk=True, paced=True):
    result = Research()
    audit = result.audit
    mapped = inspector.mapped(table)
    timer = src.Pacer()
    require(group in harvest.GROUPS, "UNSUPPORTED_PERIOD")
    require(all(harvest.FIRST <= r.date <= harvest.LAST for seq in table.values() for r in seq), "OUT_OF_WINDOW")
    for p, seq in table.items():
        paths = {k: replay(seq, k) for k in CASES}
        result.books[p] = paths
        info = {"all": overview(p, seq, paths)}
        for book in paths.values():
            audit.update(inspector.audit(book, {p: mapped[p]}))
        if group == "known" and with_walk:
            subset = {k: v.cut(RECENT) for k, v in paths.items()}
            for book in subset.values():
                audit.update(inspector.audit(book, {p: mapped[p]}))
            info["recent"] = overview(p, [d for d in seq if d.date >= RECENT], subset)
            w, forward = walk(p, seq)
            info["walk"] = w
            selection = {entry["target"]: entry["choice"] for entry in w["log"]}
            for scenario, book in forward.items():
                audit.update(inspector.audit(book, {p: mapped[p]}, assignment=selection))
                paths["walk_" + scenario] = book
            info["provisional"] = info["all"]["passed"] and info["recent"]["passed"] and w["passed"]
        # Prespecified single-slot components, never used to change the fixed pool.
        components = {}
        for rule in POOLS[p]:
            components[rule] = {}
            for scenario in ("base", "stress"):
                one = replay(seq, scenario, only=rule)
                audit.update(inspector.audit(one, {p: mapped[p]}, only=rule))
                components[rule][scenario] = measures(one)
        info["components"] = components
        result.products[p] = info
        if paced:
            timer.pace()
    portfolio = {k: shared(table, k) for k in CASES}
    for book in portfolio.values():
        audit.update(inspector.audit(book, mapped))
    result.books["portfolio"] = portfolio
    result.joint = {k: measures(v) for k, v in portfolio.items()}
    result.changes = inspector.prior_equivalence(table)
    require(len(result.changes) == sum(z["all"]["health"]["rolls"] for z in result.products.values()), "ROLL_COUNTS")
    if paced:
        timer.pace()
    return result


def run(group, check=False, *, source=None):
    require(group in harvest.GROUPS, "UNSUPPORTED_PERIOD")
    if check:
        obj = packed(archive(group))
    else:
        require(not lock(group).exists() and source is not None, "FRESH_SOURCE_REQUIRED")
        obj = harvest.scoped_source(source)
    resources = verify_sample(group, obj)
    table = load(obj["series"])
    report = compute(group, table)
    total = report.public()
    result = dict(
        sample=resources,
        ledger=dict(report.audit),
        rolls=len(report.changes),
        screen={p: r["all"]["passed"] for p, r in report.products.items()},
    )
    if check:
        keep = read(lock(group))
        keep.pop("at")
        require(keep == result and total == packed(output(group)), "RECOMPUTATION_DIFFERS")
    else:
        frozen(archive(group), obj)
        frozen(output(group), total)
        src.save(lock(group), dict(at=datetime.now(UTC).isoformat(), **result))
    print("verified" if check else "sealed", group, resources, report.audit, flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("group", choices=harvest.GROUPS)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--source", type=Path)
    opt = parser.parse_args()
    run(opt.group, opt.check, source=opt.source)
