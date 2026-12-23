"""Fix weekly historical proposals without exposing today's or recent path outcomes to the ranking."""

from __future__ import annotations
from collections import defaultdict
from datetime import date
from typing import NamedTuple
import argparse

from market_scope import HERE, PRODUCTS, SWING, read, publish, prior, require, src
from specialized_eval import archive_series
from specialized_rules import studies
from conditional import label

START = "2023"
DEST = HERE / "analog-choices.json.gz"
K = 12
MAX_AGE = 12
DIRECTIONS = ("m1", "m5", "q15", "hour", "d20", "weekly")


class Offer(NamedTuple):
    key: str
    risk: int
    coords: tuple


class Seen(NamedTuple):
    day: str
    week: tuple
    coords: tuple
    value: float


def sign(x):
    return int(x > 0) - int(x < 0)


def inputs(state, side):
    require(side in (-1, 1), "ANALOG_SIDE")
    return (*[side * sign(state[k]) for k in DIRECTIONS], side, sign(state["rel"] - 1), sign(state["oi"]))


def opportunities(row, fields, p, allowed):
    # A narrow projection. No paths, future fills, returns or later contract choices.
    available = []
    for k, event in row["events"].get(p, {}).items():
        if not event or k not in allowed:
            continue
        risk = event["risk"]
        if risk > prior.limit(prior.START) or event["reserve"] > prior.START:
            continue
        data = fields.get((row["day"], event["months"][0]))
        if not data:
            continue
        coords = inputs(data, event["side"])
        require(tuple(event["micro"]) == coords[:2], "MICRO_DIRECTION")
        available.append(Offer(k, risk, coords))
    return sorted(available)


def nearest(pool, point):
    if len(pool) < K:
        return []
    chosen = {}
    for prev in reversed(pool):
        distance = sum(abs(u - v) for u, v in zip(point, prev.coords, strict=True))
        other = chosen.get(prev.week)
        if not other or distance < other[0]:
            chosen[prev.week] = (distance, prev)
    if len(chosen) < K:
        return []
    closest = sorted(chosen.values(), key=lambda t: (t[0], -int(t[1].day.replace("-", ""))))[:K]
    return [s for _, s in closest]


def choose(options, history):
    ranked = []
    for offer in options:
        matches = nearest(history.get(offer.key, ()), offer.coords)
        if matches:
            y = sorted(s.value for s in matches)
            score = round(sum(y[:-1]) / (K - 1), 10)
            ranked.append((score, offer.risk, offer.key, [s.day for s in matches]))
    rec = {"selected": None, "reference": None, "scores": {k: s for s, _, k, _ in ranked}}
    if ranked:
        rec["reference"] = min(ranked, key=lambda t: t[1:3])[2]
        best = min(ranked, key=lambda t: (-t[0], t[1], t[2]))
        if best[0] > 0:
            rec.update(selected=best[2], neighbors=best[3])
    return rec


def eligible(weeks, index):
    require(0 <= index < len(weeks) and (index == 0 or weeks[index - 1] != weeks[index]), "WEEK_CUTOFF")
    return max(0, index - MAX_AGE)


def schedule(data, p):
    days = [r["day"] for r in data]
    require(days == sorted(set(days)) and days[0] >= "2021-01-01", "ANALOG_SESSIONS")
    weeks = [tuple(date.fromisoformat(d).isocalendar()[:2]) for d in days]
    offers = {s.key for s in studies(p)}
    require(max(s.days for s in studies(p)) <= MAX_AGE, "UNSAFE_AGE")
    states = {(r[0], r[1]): r[2] for r in read(SWING / "tapes" / (p + ".json.gz")) if r[2]}
    old = defaultdict(list)
    seen = 0
    choices = {}
    limits = {}
    start = None
    for i, day in enumerate(days):
        if i == 0 or weeks[i - 1] != weeks[i]:
            start = i
        if day < START:
            continue
        if i == start or not choices:
            # Cross-year weeks use the first trading day of the full week, not a later January cutoff.
            stop = eligible(weeks, start)
            require(stop >= seen and stop + MAX_AGE <= start, "FUTURE_WINDOW")
            for j in range(seen, stop):
                older = data[j]
                for item in opportunities(older, states, p, offers):
                    event = older["events"][p][item.key]
                    for variant in ("base", "delay"):
                        path = event["paths"][variant]
                        if isinstance(path, dict):
                            require(path["through"] <= days[j + MAX_AGE], "LONG_LABEL")
                    outcome = label(event, days[start])
                    require(outcome is not None, "UNRESOLVED_ANALOG")
                    old[item.key].append(Seen(days[j], weeks[j], item.coords, outcome))
            seen = stop
            limits[days[start]] = dict(through=days[stop - 1] if stop else None, examples=sum(map(len, old.values())))
        options = opportunities(data[i], states, p, offers)
        rec = choose(options, old)
        require(all(d <= days[stop - 1] < days[start] <= day for d in rec.get("neighbors", [])), "FUTURE_NEIGHBOR")
        choices[day] = dict(week=days[start], offers=len(options), **rec)
    return dict(choices=choices, cutoffs=limits)


def run(check=False):
    data, _ = archive_series()
    result = {}
    pace = src.Pacer()
    for p in PRODUCTS:
        result[p] = schedule(data, p)
        pace.pace()
    publish(DEST, result, check)
    print("weekly histories", len(result), len(result[PRODUCTS[0]]["cutoffs"]), "weeks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
