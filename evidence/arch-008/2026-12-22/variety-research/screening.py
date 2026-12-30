"""Research-only stage gates. Register first, collect in order, freeze, or recompute offline."""

from __future__ import annotations
import argparse
from datetime import UTC, datetime, timedelta
import gzip
import json

from collect import FILES, canonical, seal
from intervals import DELAYS
from pack import archive, package, read_package
from selection import ALPHA, BLOCKS, DRAWS, SEED, development, validation, final_stage
from signals import choices
from sources import RULES, PRODUCTS, HERE, SPLITS, OUT, Pacer, require, digest, save, log

STAGES = tuple(SPLITS)
PLAN = HERE / "protocol.json"
PROGRAM = (*FILES, "signals.py", "replay.py", "pack.py", "selection.py", "screening.py", "METHOD.md")


def definition():
    return dict(
        task="ARCH-008",
        mode="pure_script",
        version="variety-ohlc-v1",
        programs={p: digest(HERE / p) for p in PROGRAM},
        commission=digest(RULES),
        splits={s: list(pair) for s, pair in SPLITS.items()},
        delays=list(DELAYS),
        resampling=dict(alpha=ALPHA, blocks=list(BLOCKS), draws=DRAWS, seed=SEED),
        pool={p: [c.code for c in choices(p)] for p in PRODUCTS},
        freeze_order=list(STAGES),
        simulation_change=False,
        live_routing=False,
    )


def read(path):
    return json.loads(path.read_text())


def report_path(stage):
    return HERE / f"{stage}.freeze.json"


def metric_path(stage):
    return HERE / f"{stage}.metrics.json.gz"


def metrics(stage):
    return json.loads(gzip.decompress(metric_path(stage).read_bytes()))


def register():
    if PLAN.exists():
        require(read(PLAN)["method"] == definition(), "PROTOCOL_CHANGED")
        return
    require(not any((OUT / "panels" / s).exists() for s in STAGES[1:]), "PREEXISTING_TEST")
    save(PLAN, dict(registered=datetime.now(UTC).isoformat(), method=definition()))


def authorize(stage):
    require(read(PLAN)["method"] == definition(), "PROTOCOL_CHANGED")
    time = read(PLAN)["registered"]
    for prev in STAGES[: STAGES.index(stage)]:
        report = read(report_path(prev))
        require(
            report["stage"] == prev
            and report["protocol"] == digest(PLAN)
            and report["at"] > time
            and report["derived"] == digest(archive(prev))
            and report["metrics"] == digest(metric_path(prev)),
            "PREVIOUS_STAGE_REQUIRED",
        )
        time = report["at"]


def earlier(stage):
    idx = STAGES.index(stage)
    return read(report_path(STAGES[idx - 1])) if idx else None


def pool(stage, previous):
    if stage == "fit":
        return definition()["pool"]
    if stage == "check":
        return {p: [x["code"] for _, x in sorted(previous["items"][p]["leaders"].items())] for p in PRODUCTS}
    return {p: [previous["items"][p]["choice"]] for p in PRODUCTS}


def chronology(stage, source, previous):
    lo, hi = SPLITS[stage]
    runs = source["collection"]["runs"]
    require(runs and lo <= runs[0]["first"] <= runs[-1]["last"] <= hi, "DATE_RANGE")
    for a, b in zip(runs, runs[1:]):
        require(a["last"] < b["first"], "OVERLAPPED_RUNS")
    if previous:
        prior = datetime.fromisoformat(previous["at"])
        require(
            all(datetime.fromisoformat(r["finished"]) - timedelta(seconds=r["wall"]) > prior for r in runs),
            "DECISIONS_NOT_FROZEN_BEFORE_READING",
        )
        require(previous["stage"] == STAGES[STAGES.index(stage) - 1], "STAGE_ORDER")


def compute(stage, source, previous, timer=None):
    chronology(stage, source, previous)
    target = pool(stage, previous)
    items = {}
    details = {}
    for p in PRODUCTS:
        receipt = source["receipts"][p]
        require(receipt["signals"] == target[p], "UNREGISTERED_RULE")
        if stage == "fit":
            info, stats = development(p, receipt, timer)
        elif stage == "check":
            info, stats = validation(p, receipt, previous["items"][p])
        else:
            info, stats = final_stage(p, receipt, previous["items"][p], seen=stage == "seen")
        items[p] = info
        details[p] = stats
        if timer:
            timer.pace()
    return items, details


def freeze(stage):
    authorize(stage)
    if report_path(stage).exists():
        verify(stage)
        return
    t = Pacer()
    prior = earlier(stage)
    active = pool(stage, prior)
    package(stage, active, pacer=t)
    data = read_package(stage)
    selected, all_results = compute(stage, data, prior, t)
    seal(metric_path(stage), all_results)
    save(
        report_path(stage),
        dict(
            stage=stage,
            at=datetime.now(UTC).isoformat(),
            protocol=digest(PLAN),
            derived=digest(archive(stage)),
            metrics=digest(metric_path(stage)),
            items=selected,
        ),
    )
    log("frozen", stage, len(selected), "products", sum(len(v) for v in all_results.values()), "rules")


def verify(stage):
    authorize(stage)
    record = read(report_path(stage))
    data = read_package(stage)
    outputs, result = compute(stage, data, earlier(stage))
    require(
        record["stage"] == stage
        and record["protocol"] == digest(PLAN)
        and record["derived"] == digest(archive(stage))
        and record["metrics"] == digest(metric_path(stage))
        and canonical(outputs) == canonical(record["items"])
        and canonical(result) == canonical(metrics(stage)),
        "OFFLINE_DIVERGENCE",
    )
    require(record["at"] >= max(x["finished"] for x in data["collection"]["runs"]), "INVALID_FREEZE_TIME")
    log("offline replay matches", stage, sum(len(v) for v in result.values()), "policies")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=["register", "freeze", "verify"])
    ap.add_argument("stage", choices=STAGES, nargs="?")
    args = ap.parse_args()
    if args.mode == "register":
        register()
    elif args.mode == "freeze":
        require(args.stage is not None, "STAGE_REQUIRED")
        freeze(args.stage)
    else:
        for stage in (args.stage,) if args.stage else STAGES:
            verify(stage)


if __name__ == "__main__":
    main()
