"""Closed annual archives and prior-only market snapshots. No connection to the weekly store."""

from __future__ import annotations
from dataclasses import dataclass
from medium_source import (
    HERE,
    STAGE,
    DAYS,
    PRODUCTS,
    YEARS,
    LAST,
    INDEX,
    WARM,
    start,
    month,
    features,
    outpath,
    publish,
    read,
    require,
)
from medium_rules import panel, signals, regime


@dataclass(slots=True)
class Entry:
    symbol: str
    checks: list
    paths: dict
    votes: dict
    state: str
    stats: dict


@dataclass(slots=True)
class Universe:
    years: tuple
    rows: list

    @property
    def end(self):
        return LAST[self.years[-1]]


def records(y):
    closed = outpath(y)
    if closed.is_file():
        return read(closed)
    pending = outpath(y, STAGE)
    meta = pending.with_suffix(".done.json")
    require(meta.is_file() and read(meta)["year"] == y, "NO_CLOSED_YEAR")
    data = read(pending)
    require(data["coverage"] == read(meta)["coverage"], "YEAR_COVERAGE")
    return data


def archive():
    from medium_collect import provenance

    require(provenance() == read(STAGE / "inputs.json"), "BINDINGS")
    log = []
    for y in YEARS:
        item = records(y)
        meta = read(outpath(y, STAGE).with_suffix(".done.json"))
        require(item["year"] == meta["year"] == y and item["coverage"] == meta["coverage"], "YEAR_SEAL")
        publish(outpath(y), item)
        log.append(meta)
    publish(HERE / "collection.json", dict(years=log, origin="86753b0", first=DAYS[0], last=DAYS[-1]))


def load(last=YEARS[-1]):
    require(last in YEARS, "YEAR")
    years = tuple(y for y in YEARS if y <= last)
    data = [{} for _ in DAYS[: LAST[last] + 1]]
    prior = features()
    returns = {p: [] for p in PRODUCTS}
    for y in years:
        batch = records(y)
        require(batch["year"] == y and set(batch["series"]) == set(PRODUCTS), "BATCH_KEY")
        lookup = {}
        for p, seq in batch["series"].items():
            lookup[p] = {INDEX[r[0]]: r for r in seq}
            expected = [i for i, d in enumerate(DAYS) if i >= start(p) and int(d[:4]) == y]
            require(list(lookup[p]) == expected and len(seq) == len(expected), "ORDER")
        for i in range((LAST[y - 1] + 1) if y != 2021 else 0, LAST[y] + 1):
            # This date's returns are appended after all ten signal decisions.
            day = DAYS[i]
            group = panel(returns, i)
            for p in PRODUCTS:
                if i < start(p):
                    continue
                d, s, ret, checks, paths = lookup[p][i]
                valid = i >= start(p) + WARM and i in prior[p]
                require(d == day and s == month(p, i) and bool(checks) == bool(paths) == valid, "DECISION_SHAPE")
                if valid:
                    require(i < LAST[y] and s == month(p, i - 1), "NEW_CONTRACT")
                    votes = signals(p, prior[p][i], group, int(day[5:7]))
                    a = group[p]
                    data[i][p] = Entry(s, checks, paths, votes, regime(a["percentile"]), a)
            for p in PRODUCTS:
                change = lookup[p][i][2] if i >= start(p) else None
                require((change is None) == (i <= start(p)) and len(returns[p]) == i, "RETURN_ALIGNMENT")
                returns[p].append(change)
        del lookup, batch
    return Universe(years, data)
