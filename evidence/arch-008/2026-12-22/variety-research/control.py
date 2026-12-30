"""One common trend control, fixed before 2024 validation. Never substitutes for a selected rule."""

from __future__ import annotations

import argparse
from datetime import datetime, UTC
import gzip
import json
import math

import numpy as np

from collect import canonical, seal
from pack import evaluate, load_rows, read_package, unpack
from replay import simulate
from screening import authorize, read, report_path, PLAN
from selection import review, quality, holdout_checks, statistics, SEED, BLOCKS, DRAWS
from signals import snapshots, sign, Candidate
from sources import HERE, OUT, PRODUCTS, Pacer, SPLITS, require, digest, save

CONTROL = Candidate("slow_vote", "SW", "低换手趋势对照", "仅作事前固定对照，不参与选优。")
CONTROL_PLAN = HERE / "control-plan.json"
DETAILS = HERE / "control-results.json.gz"
JOINT_ALPHA = 0.05 / (2 * len(PRODUCTS))


def plan():
    return dict(
        method=digest(PLAN),
        control=digest(__file__),
        explanation=digest(HERE / "CONTROL.md"),
        name=CONTROL.code,
        registered_trials=2 * len(PRODUCTS),
        primary_unchanged=True,
        selection=False,
        separate_sensitivity="initial stop-budget veto on original selected proposal, no promotion",
        tail=JOINT_ALPHA,
    )


def register():
    if CONTROL_PLAN.exists():
        require(read(CONTROL_PLAN)["method"] == plan(), "CONTROL_CHANGED")
        return
    require(not (OUT / "panels/check").exists() and not report_path("fit").exists(), "LATE_CONTROL")
    save(CONTROL_PLAN, dict(at=datetime.now(UTC).isoformat(), method=plan()))


def features(snapshot):
    """Only coarse, closed-bar directions. The late quote and any forward payoff are inaccessible."""
    h, x = snapshot.higher, snapshot.bars.get("late")
    if "d60" not in h or not x or snapshot.relative is None:
        return None
    votes = [sign(h["d5"]), sign(h["d20"]), sign(h["d60"]), sign(h["week"]), sign(snapshot.relative)]
    confirm = [int(s * x["m15"] >= -0.10 and s * x["m5"] >= 0 and s * x["m1"] >= -0.05) for s in (1, -1)]
    return votes + confirm


def target(last, observation, changed):
    if observation is None:
        return 0
    score = sum(observation[:5])
    if not changed and score * last > 0:
        return last
    if score >= 3 and observation[5]:
        return 1
    if score <= -3 and observation[6]:
        return -1
    return 0


def prepare(stage, timer):
    authorize(stage)
    require(read(CONTROL_PLAN)["method"] == plan(), "CONTROL_NOT_FROZEN")
    require(report_path(stage).is_file(), "PRIMARY_FREEZE_REQUIRED")
    source = read_package(stage)
    if stage != "fit":
        start = datetime.fromisoformat(read(CONTROL_PLAN)["at"]).timestamp()
        require(
            all(
                datetime.fromisoformat(r["finished"]).timestamp() - r["wall"] > start
                for r in source["collection"]["runs"]
            ),
            "AFTER_CONTROL",
        )
    rows, stats = load_rows(stage)
    require(source["collection"] == stats, "SOURCE_DIFFERENCE")
    snaps = snapshots(rows)
    result = {}
    for p in PRODUCTS:
        extra = []
        panel = rows[p]
        records = source["receipts"][p]["records"]
        require([a[0] for a in records] == list(panel), "MISALIGNED_CONTROL")
        prior = None
        for d, s, full, mask, _, cash in records:
            r = panel[d]
            cross = r["from_prior"]
            valid_link = (
                prior
                and cross
                and prior["contract"] == cross["contract"]
                and prior.get("days_hash") == cross["days_hash"]
                and cross["n"] == r["n"] + 15
            )
            extra.append([features(snaps[p][d]), cross["SW"] if valid_link and "SW" not in cash else None])
            prior = r
        result[p] = extra
        timer.pace()
    seal(HERE / f"{stage}.control.json.gz", result)


def make_panel(p, receipt, supplement):
    main, _, _ = unpack(p, receipt)
    directions = []
    old, prior = 0, None
    for (d, r), (x, sw) in zip(main.items(), supplement, strict=True):
        s = r["contract"]
        if sw:
            require(prior is not None, "NO_PRIOR_CONTRACT")
            carry = r["from_prior"]
            if not carry:
                r["from_prior"] = {"contract": prior, "days_hash": True, "SW": sw}
            else:
                require(carry["contract"] == prior and "SW" not in carry, "WRONG_CARRY")
                carry["SW"] = sw
        old = target(old, x, s != prior)
        directions.append(old)
        prior = s
    return main, tuple(directions)


def lower_bands(p, daily):
    """Separate implementation, same resamples and stricter 20-test lower tail."""
    n = len(daily)
    readings = []
    for b in BLOCKS:
        rng = np.random.default_rng(np.random.SeedSequence([SEED, PRODUCTS.index(p), b]))
        starts = rng.integers(n, size=(DRAWS, n // b + 1))
        # Sum by taking every offset in a circular block, with an exact partial tail.
        arr = np.asarray(daily, dtype="int64")
        ret = np.zeros(DRAWS, dtype="int64")
        for offset in range(b):
            cols = n // b + int(offset < n % b)
            ret += arr[(starts[:, :cols] + offset) % n].sum(1)
        ret.sort()
        readings.append(
            dict(
                block=b,
                low=int(ret[math.ceil(JOINT_ALPHA * DRAWS) - 1]),
                primary_low=int(ret[math.ceil(0.005 * DRAWS) - 1]),
            )
        )
    return readings


def veto(p, data, candidate):
    """Cash sensitivity only. Re-evaluate turnover after vetoes, never remove trades from a finished P&L."""
    from signals import BOOK
    from intervals import CROSS
    from reconcile import limits

    panel, tape, _ = data
    h = BOOK[candidate].horizon
    records = list(panel.values())
    cross = h in CROSS
    decisions = list(tape[candidate])
    cap = limits()
    vetoes = 0
    for i in range(len(records) - int(cross)):
        if not decisions[i]:
            continue
        row = records[i + 1]["from_prior"] if cross else records[i]["moves"]
        if not row or h not in row:
            continue
        path = row[h][int(decisions[i] < 0)]
        if isinstance(path, str):
            continue
        # Field 14 depends only on pre-entry ATR, opening print, schedule, stated fees and tick.
        if path[14] > cap:
            decisions[i] = 0
            vetoes += 1
    _, book = simulate(p, BOOK[candidate], panel, tuple(decisions))
    a = book["base"].metrics
    return dict(
        vetoed_intervals=vetoes,
        trades=a["trades"],
        net=a["net"],
        stress=book["stress"].metrics["net"],
        losses_above=sum(t["net"] < -cap for t in book["base"].deals),
        worst=a["worst"],
    )


def evaluate_stage(stage, earlier, timer=None):
    archive = read_package(stage)
    histories = json.loads(gzip.decompress((HERE / f"{stage}.control.json.gz").read_bytes()))
    main = read(report_path(stage))["items"]
    report = {}
    for p in PRODUCTS:
        receipt = archive["receipts"][p]
        panel, signals = make_panel(p, receipt, histories[p])
        valid = tuple(int(x[0] is not None) for x in histories[p])
        _, ledgers = simulate(p, CONTROL, panel, signals, valid)
        stats = statistics(ledgers)
        row = {
            "stats": {
                k: {
                    key: m[key]
                    for key in (
                        "valid",
                        "trades",
                        "intervals",
                        "gross",
                        "fees",
                        "slip",
                        "net",
                        "drawdown",
                        "half",
                        "issues",
                    )
                }
                for k, m in stats.items()
            }
        }
        if stage in ("fit", "check"):
            # Same SW trade-count thresholds as the primary class. No scores or winners transferred.
            screening = review("trend", stats, stage == "fit")
            row.update(passed=screening["pass_screen"] and quality(receipt["quality"]), failed=screening["failed"])
        elif stage in ("test", "seen"):
            code = main[p]["choice"]
            data = unpack(p, receipt)
            _, primary = evaluate(p, data, code, True)
            row.update(selected=code, budget=veto(p, data, code))
            if stage == "test":
                eligible = all(earlier[key][p]["passed"] for key in ("fit", "check"))
                bounds = lower_bands(p, ledgers["base"].daily) if stats["base"]["valid"] else []
                gates = holdout_checks("trend", stats, bounds, eligible, receipt["quality"])
                primary_bounds = lower_bands(p, primary["base"].daily) if primary["base"].metrics["valid"] else []
                require(
                    [r["primary_low"] for r in primary_bounds] == [r["low"] for r in main[p]["bounds"]],
                    "BOOTSTRAP_DIFFERENCE",
                )
                row.update(
                    passed=all(gates.values()),
                    failed=[k for k, v in gates.items() if not v],
                    bounds=bounds,
                    primary_bounds=primary_bounds,
                    primary_joint=main[p]["passed"] and all(b["low"] > 0 for b in primary_bounds),
                )
            else:
                row["passed"] = quality(receipt["quality"]) and all(
                    stats[n]["valid"] and stats[n]["net"] > 0 for n in ("base", "stress", "later", "combined")
                )
        report[p] = row
        if timer:
            timer.pace()
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=["register", "prepare", "report", "verify"])
    parser.add_argument("stage", choices=tuple(SPLITS), nargs="?")
    args = parser.parse_args()
    if args.task == "register":
        register()
        return
    require(read(CONTROL_PLAN)["method"] == plan(), "CONTROL_NOT_FROZEN")
    if args.task == "prepare":
        require(args.stage is not None, "MISSING_STAGE")
        prepare(args.stage, Pacer())
        print("prepared", args.stage)
    else:
        result = {}
        timer = Pacer() if args.task == "report" else None
        for stage in SPLITS:
            result[stage] = evaluate_stage(stage, result, timer)
        if args.task == "verify":
            require(gzip.decompress(DETAILS.read_bytes()) == canonical(result), "CONTROL_DISAGREEMENT")
        else:
            seal(DETAILS, result)
        print("control", args.task, "ok", sum(v["passed"] for v in result["test"].values()), "of 10")


if __name__ == "__main__":
    main()
