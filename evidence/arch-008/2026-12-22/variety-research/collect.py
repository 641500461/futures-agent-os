"""One local TqBacktest at a time. Persist only derived event summaries, never SDK bars."""

from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import datetime, UTC
import gzip
from hashlib import sha256
import json
from pathlib import Path
import resource
import subprocess
import sys
import time

from sources import (
    OUT,
    HERE,
    SPLITS,
    PRODUCTS,
    RULES,
    calendar,
    log,
    require,
    read,
    connection,
    digest,
    Pacer,
    scoped,
    save,
    specs,
)
from intervals import active_day, prior_position

FILES = ("historical-use.json", "sources.py", "intervals.py", "collect.py")
WIDTH = 17


def identity():
    return {**{p: digest(HERE / p) for p in FILES}, "costs": digest(RULES), "dates": digest(OUT / "dates.json")}


def check_stage(stage):
    if stage == "fit":
        return
    from screening import authorize

    authorize(stage)


def chunks(rows, stage):
    a, b = SPLITS[stage]
    idx = [i for i, (d, _, _) in enumerate(rows) if a <= d.isoformat() <= b]
    require(
        idx and idx == list(range(min(idx), max(idx) + 1)) and 0 < min(idx) <= max(idx) < len(rows) - 1, "DATE_RANGE"
    )
    return [(i, min(i + WIDTH, idx[-1] + 1)) for i in idx[::WIDTH]]


def locations(stage, chunk):
    folder = OUT / "panels" / stage
    return folder / f"{chunk:03}.json.gz", folder / f"{chunk:03}.run.json"


def canonical(obj):
    return (json.dumps(obj, allow_nan=False, separators=(",", ":"), sort_keys=True) + "\n").encode()


def seal(path, obj):
    value = canonical(obj)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        require(gzip.decompress(path.read_bytes()) == value, "PANEL_CHANGED")
    else:
        scratch = path.with_suffix(".partial")
        scratch.write_bytes(gzip.compress(value, compresslevel=3, mtime=0))
        scratch.replace(path)
    return sha256(value).hexdigest()


def jobs(rows, lo, hi):
    active, old = defaultdict(list), defaultdict(list)
    keys = {}
    for i in range(lo, hi):
        for p, s in rows[i][2].items():
            if s:
                keys[s] = p
                active[s].append(i)
            prior = rows[i - 1][2][p]
            if prior and s:
                keys[prior] = p
                old[prior].append(i)
    return keys, active, old


def size(p, n):
    # 150-minute nights in older contracts, 240 for CU, 330 for AU. Extra space for prior mark and anchor.
    count = {"SHFE.au": 555, "SHFE.cu": 465, "DCE.lh": 225}.get(p, 375)
    return min(n * count + 390, 10000)


def fetch(rows, lo, hi, timer, trace=False):
    first, previous, _ = rows[lo]
    last, anchor = rows[hi - 1][0], rows[hi][0]
    keys, active, old = jobs(rows, lo, hi)
    products = {p: {} for p in PRODUCTS}
    carry = {}
    log("begin", first, last, "dated", len(keys), "anchor", anchor)
    with connection(anchor) as api:
        ticks = specs(api, keys)
        timer.pace()
        for symbol, p in sorted(keys.items()):
            if trace:
                log("fetch", symbol)
            daily, minutes = read(api, symbol, p, first, previous, last, 155, size(p, hi - lo))
            for idx in active[symbol]:
                d, prev, _ = rows[idx]
                past = [r[0] for r in rows[idx - 80 : idx]]
                products[p][d.isoformat()] = active_day(d, prev, p, symbol, minutes, daily, past)
            for idx in old[symbol]:
                d, prev, _ = rows[idx]
                past = [r[0] for r in rows[idx - 80 : idx]]
                carry[p, d.isoformat()] = prior_position(d, prev, p, symbol, minutes, daily, past)
            del daily, minutes
            timer.pace()
    for p, dates in products.items():
        for d, row in dates.items():
            row["from_prior"] = carry.get((p, d))
    return dict(
        first=first.isoformat(), last=last.isoformat(), after=anchor.isoformat(), spec_ticks=ticks, rows=products
    )


def collect(stage, n, trace):
    timer = Pacer()
    rows = calendar()
    check_stage(stage)
    lo, hi = chunks(rows, stage)[n]
    folder, where = locations(stage, n)
    code = identity()
    save(folder.parent / "version.json", code)
    require(not where.exists(), "BATCH_COMPLETE")
    obj = fetch(rows, lo, hi, timer, trace)
    require(identity() == code, "VERSION_CHANGED")
    h = seal(folder, obj)
    arr = [r for product in obj["rows"].values() for r in product.values()]
    count = sum(r["n"] for r in arr)
    incomplete = sum(r["day"] != [75, 60, 90] for r in arr)
    ready = sum(bool(r["x"]) for r in arr)
    timer.pace()
    info = dict(
        first=obj["first"],
        last=obj["last"],
        finished=datetime.now(UTC).isoformat(),
        contracts=len(obj["spec_ticks"]),
        days=len(arr),
        minutes=count,
        incomplete=incomplete,
        ready=ready,
        sha256=h,
        wall=round(time.monotonic() - timer.wall, 3),
        cpu=round(time.process_time() - timer.cpu, 3),
        max_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    save(where, info)
    log(
        "done",
        stage,
        n,
        "days",
        len(arr),
        "ready",
        ready,
        "incomplete",
        incomplete,
        "minutes",
        count,
        "wall",
        info["wall"],
        "cpu",
        info["cpu"],
        "MiB",
        info["max_rss"] // 1048576,
    )


def read_panel(stage, n, full=False):
    path, rec = locations(stage, n)
    require(json.loads((path.parent / "version.json").read_text()) == identity(), "PANEL_VERSION")
    data = gzip.decompress(path.read_bytes())
    require(sha256(data).hexdigest() == json.loads(rec.read_text())["sha256"], "PANEL_CORRUPT")
    result = json.loads(data)
    return result if full else result["rows"]


def run():
    args = argparse.ArgumentParser()
    args.add_argument("stage", choices=list(SPLITS))
    args.add_argument("--index", type=int)
    args.add_argument("--trace", action="store_true")
    args.add_argument("--limit", type=int)
    opt = args.parse_args()
    if opt.index is not None:
        require(opt.index >= 0, "NEGATIVE_INDEX")
        collect(opt.stage, opt.index, opt.trace)
        return
    check_stage(opt.stage)
    windows = chunks(calendar(), opt.stage)
    for n in range(len(windows))[: opt.limit]:
        if locations(opt.stage, n)[1].exists():
            read_panel(opt.stage, n)
            continue
        rc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(__file__).resolve()),
                opt.stage,
                "--index",
                str(n),
                *(["--trace"] if opt.trace else []),
            ],
            timeout=420,
            check=False,
        ).returncode
        if rc:
            raise RuntimeError("BATCH_STOPPED")
    log("complete", opt.stage, "windows", min(opt.limit or len(windows), len(windows)))


if __name__ == "__main__":
    scoped(run)
