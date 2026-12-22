"""One offline check. The optional local log capture only reads derived files."""

import argparse
from datetime import datetime
import gzip
import json

from audit import calculate, check, read
from prepare import detached, validate
from report import collect, markdown, page
from screen import COSTS, DAYS, OUT, HERE, PLAN, digest, displayed_net, sha, verified_report, write_once
from historical import LOCAL
from retained import verify_totals, PRIOR
from compare_source import verify as verify_repeat
from overlap import verify as verify_overlap

LOG = HERE / "screening-log.json"


def timestamp(file):
    return datetime.fromtimestamp(file.stat().st_mtime, LOCAL).isoformat(timespec="microseconds")


def local_log():
    events = {}
    for name in COSTS:
        train = OUT / "research-only" / (name + "-training.json")
        score = OUT / "research-only" / (name + "-result.json")
        folder = DAYS / name
        events[name] = dict(
            training_receipts_through=timestamp(folder / (PLAN["train_end"] + ".json")),
            training_selection=timestamp(train),
            first_test_receipt=timestamp(sorted(folder.glob("*.json"))[65]),
            last_test_receipt=timestamp(folder / (PLAN["sample"][1] + ".json")),
            first_score=timestamp(score),
            selection=sha(json.loads(train.read_text())),
            score=sha(json.loads(score.read_text())),
        )
    return dict(
        basis="Local file modification times, Asia/Shanghai. Selection after the last training-day receipt and before the first held-out daily receipt. Both arms were evaluated by the same rule code.",
        instruments=events,
    )


def check_log(log, results):
    frozen = read("selection.json")["instruments"]
    check(set(log["instruments"]) == set(COSTS), "INCOMPLETE_STAGE_LOG")
    for n, stamp in log["instruments"].items():
        start, choice, end, result = [
            datetime.fromisoformat(stamp[k])
            for k in ("training_receipts_through", "training_selection", "last_test_receipt", "first_score")
        ]
        check(
            start <= choice < datetime.fromisoformat(stamp["first_test_receipt"]) <= end <= result,
            "MISORDERED_SELECTION",
        )
        check(
            stamp["selection"] == sha(frozen[n]) and stamp["score"] == sha(results["instruments"][n]),
            "PARTIAL_RESULT_CHANGED",
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture-local-log", action="store_true")
    args = parser.parse_args()
    results = verified_report()
    if args.capture_local_log:
        entries = local_log()
        check_log(entries, results)
        write_once(LOG, entries)
        print("Per-instrument training and test files agree with combined results")
        return
    check_log(read(LOG.name), results)
    audit = calculate()
    check(audit == read("audit-summary.json"), "AUDIT_MISMATCH")
    repeated = read("repeat.json")
    stored = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))
    retained = read("retained.json")
    verify_totals(retained, json.loads(PRIOR.read_text()))
    verify_repeat(repeated, retained, stored["rows"], read("selection.json")["instruments"])
    hits = verify_overlap(results, stored["rows"])
    policy = detached(read("scope.json")["profile"], results, digest(HERE / "results.json"))
    check(policy == read("review-policy.json"), "DETACHED_POLICY_CHANGED")
    gates = validate(policy)
    check(sum(gates.values()) == len(COSTS), "REVIEW_ELIGIBILITY_MISMATCH")
    replay = read("policy-replay.json")
    check(replay["policy_sha256"] == digest(HERE / "review-policy.json"), "REPLAY_PROFILE_MISMATCH")
    check(
        not replay["execution_authority"] and replay["order_calls"] == replay["provider_calls"] == 0, "EXTERNAL_EFFECTS"
    )
    check(
        set(replay["counts"]) == set(COSTS)
        and sum(sum(c.values()) for c in replay["counts"].values()) == replay["inputs"],
        "REPLAY_COHORT",
    )
    for n, record in replay["counts"].items():
        expected = (
            "INDEPENDENT_REVIEW_REQUIRED"
            if results["instruments"][n]["status"] == "RESEARCH_PASS"
            else "HISTORICAL_SCREEN_NOT_PASSED"
        )
        check(set(record) == {expected} and record[expected] > 0, "UNEXPECTED_RELEASE")
    data = collect(results)
    check(
        (HERE / "report.md").read_text() == markdown(data) and (HERE / "report.html").read_text() == page(data),
        "REPORT_CHANGED",
    )
    check(data["inputs"] == sum(x["retained"]["rounds"] for x in data["series"]), "SNAPSHOT_COHORT")
    for n, item in results["instruments"].items():
        path = item["test"]["paths"]["180"]
        print(n, item["arm"], item["status"], item["test"]["candidates"], path["closed"], displayed_net(path, "1"))
    print(
        "OK",
        data["minutes"],
        "source minutes,",
        data["inputs"],
        "original inputs,",
        hits,
        "time-aligned triggers,",
        replay["inputs"],
        "disconnected replays,",
        gates,
    )


if __name__ == "__main__":
    main()
