"""Offline research receipts. No source prices, quantities, positions, account data or SDK records."""

from __future__ import annotations
from collections import Counter
from datetime import date
import gzip
from hashlib import sha256
import json
from pathlib import Path

from collect import read_panel, locations, chunks, calendar, canonical, seal
from intervals import WITHIN, CROSS
from replay import simulate
from signals import BOOK, snapshots, propose
from sources import PRODUCTS, HERE, SPLITS, require, exact, Pacer

KEYS = ("night", "open", "hour", "pm", "late")
SYMBOLS = "-0+"
PHASES = tuple(WITHIN) + CROSS


def expected_night(p, d, previous):
    if p == "DCE.lh" or "2020-02-03" <= d <= "2020-05-06":
        return 0
    if previous is not None:
        before = date.fromisoformat(previous)
        if (date.fromisoformat(d) - before).days != (3 if before.weekday() == 4 else 1):
            return 0
    if p.startswith("DCE.") and d < "2019-04-01":
        return 0 if p in ("DCE.c", "DCE.pp") else 150
    if p == "CZCE.CF" and d < "2019-12-12":
        return 150
    regular = {"SHFE.cu": 240, "SHFE.au": 330}.get(p, 120)
    return regular - (90 if d == "2019-12-26" else 0)


def compress_rows(p, rows, snaps, codes):
    """A compact direction tape and cash projections for each horizon used by a registered rule."""
    retain = {BOOK[code].horizon for code in codes}
    seq = []
    quality = Counter()
    sig = sha256()
    contracts = set()
    prior = None
    for d, r in rows.items():
        s = r["contract"]
        require(exact(p, s), "BAD_TICKER")
        contracts.add(s)
        quality["days"] += 1
        quality["minutes"] += r["n"]
        quality["night_days"] += int(bool(r["night"]))
        quality["full_days"] += int(r["day"] == [75, 60, 90])
        scheduled = expected_night(p, d, seq[-1][0] if seq else None)
        # On the first date of a stage, a holiday or an ordinary night is possible.
        quality["irregular_nights"] += int(r["night"] != scheduled and bool(seq or r["night"]))
        quality["daily_context"] += int("higher" in r)
        if prior:
            quality["rolls"] += int(prior["contract"] != s)
        snap = snaps[d]
        mask = sum(1 << i for i, k in enumerate(KEYS) if k in snap.bars and snap.higher)
        proposals = "".join(SYMBOLS[propose(BOOK[code], snap) + 1] for code in codes)
        link = r["from_prior"]
        paired = (
            prior is not None
            and link is not None
            and prior["contract"] == link["contract"]
            and prior.get("days_hash") == link.get("days_hash")
            and link["n"] == r["n"] + 15
        )
        quality["broken_links"] += int(prior is not None and "late" in prior["x"] and not paired)
        paths = {}
        for h in PHASES:
            if h not in retain:
                continue
            if h in CROSS:
                if paired:
                    paths[h] = link[h]
            elif h in r["moves"]:
                paths[h] = r["moves"][h]
        seq.append([d, s, int(r["day"] == [75, 60, 90]), mask, proposals, paths])
        sig.update(canonical([d, s, r["audit"], r.get("days_hash"), link.get("audit") if link else None, r["step"]]))
        prior = r
    quality["contracts"] = len(contracts)
    return dict(signals=codes, records=seq, source=sig.hexdigest(), quality=dict(quality))


def load_rows(stage, limit=None):
    rows = {p: {} for p in PRODUCTS}
    runs = []
    metadata = {}
    for n in range(len(chunks(calendar(), stage)))[:limit]:
        batch = read_panel(stage, n, full=True)
        runs.append(json.loads(locations(stage, n)[1].read_text()))
        metadata.update(batch["spec_ticks"])
        for p, book in batch["rows"].items():
            require(not rows[p].keys() & book.keys(), "DUPLICATED_DAY")
            rows[p].update(book)
    if limit is None:
        lo, hi = SPLITS[stage]
        dates = calendar()
        for p in PRODUCTS:
            expected = [d.isoformat() for d, _, daily in dates if lo <= d.isoformat() <= hi and daily[p]]
            require(list(rows[p]) == expected, "MISSING_DAY")
    return rows, dict(runs=runs, contract_count=len(metadata))


def archive(stage):
    return HERE / (stage + ".derived.json.gz")


def package(stage, active, target=None, limit=None, pacer=None):
    require(limit is None or target is not None, "PARTIAL_ARCHIVE")
    timer = pacer or Pacer()
    rows, run = load_rows(stage, limit)
    snaps = snapshots(rows)
    out = {}
    for p, book in rows.items():
        out[p] = compress_rows(p, book, snaps[p], active[p])
        timer.pace()
    seal(Path(target) if target is not None else archive(stage), dict(stage=stage, receipts=out, collection=run))


def read_package(stage, path=None):
    obj = json.loads(gzip.decompress((path or archive(stage)).read_bytes()))
    require(obj["stage"] == stage and set(obj["receipts"]) == set(PRODUCTS), "BAD_ARCHIVE")
    return obj


def unpack(p, receipt, lo="", hi="9999-12-31"):
    """Crop signal dates, reset flat, force a close at the last known mark of the period."""
    codes = receipt["signals"]
    panel = {}
    tape = {code: [] for code in codes}
    controls = {k: [] for k in KEYS}
    prev = None
    for d, s, full, mask, direction, moves in receipt["records"]:
        if d < lo or d > hi:
            continue
        require(exact(p, s) and d not in panel, "MISSING_DELIVERY")
        for code, v in zip(codes, direction, strict=True):
            require(v in SYMBOLS and (v == "0" or mask & (1 << KEYS.index(BOOK[code].key))), "INVALID_SIGNAL")
            tape[code].append(SYMBOLS.index(v) - 1)
        for index, key in enumerate(KEYS):
            controls[key].append(int(bool(mask & (1 << index))))
        link = None
        if prev is not None and any(h in moves for h in CROSS):
            # Links are emitted only after checking the original ticker and strict daily prefix.
            link = {"contract": prev, "days_hash": True, **{h: r for h, r in moves.items() if h in CROSS}}
        panel[d] = {
            "contract": s,
            "day": [75, 60, 90] if full else [],
            "from_prior": link,
            "moves": {h: r for h, r in moves.items() if h in WITHIN},
            "days_hash": True,
        }
        prev = s
    return panel, tape, controls


def evaluate(p, data, code, controls=False):
    panel, tape, availability = data
    policy = BOOK[code]
    return simulate(p, policy, panel, tuple(tape[code]), tuple(availability[policy.key]) if controls else None)
