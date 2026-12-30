"""Independently verify chronological data and the least-squares prediction path."""

import argparse
import csv
from datetime import datetime, timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np


LOCAL = ZoneInfo("Asia/Shanghai")
MINUTE = timedelta(minutes=1)


def source(path):
    with path.open() as stream:
        return {
            datetime.fromtimestamp(int(row["datetime"]) // 10**9, LOCAL): {
                key: D(row[key]) for key in ("open", "high", "low", "close", "volume")
            }
            for row in csv.DictReader(stream)
        }


def prior_features(bars, decision):
    earlier = [bars[decision - MINUTE * offset] for offset in range(15, 0, -1)]
    latest = earlier[-5:]
    closing = earlier[-1]["close"]
    low = min(row["low"] for row in earlier)
    high = max(row["high"] for row in earlier)
    volume = sum(row["volume"] for row in earlier)
    return [
        float((closing - latest[0]["open"]) / 5),
        float((closing - earlier[0]["open"]) / 5),
        float((max(in_bar["high"] for in_bar in latest) - min(in_bar["low"] for in_bar in latest)) / 5),
        float((high - low) / 5),
        float((closing - low) / (high - low) * 2 - 1) if high > low else 0.0,
        float(sum(in_bar["volume"] for in_bar in latest) * 3 / volume - 1) if volume else 0.0,
    ]


def cash_change(opening, close, direction):
    return (direction * (close - opening) - (opening + close) * D("0.00020")) * 16


def earlier_path(bars, decision, direction, penalty=10, hold_minutes=10, *, revalidate_wait=False):
    past = [bars[decision - MINUTE * offset] for offset in range(1, 6)]
    stop = min(row["low"] for row in past) - 5 if direction == 1 else max(row["high"] for row in past) + 5
    decision_close = past[0]["close"]
    price_cap = stop - direction * penalty
    if (
        direction * (decision_close - stop) <= 0
        or -cash_change(decision_close + direction * penalty, price_cap, direction) > 1000
    ):
        return D(0), "CURRENT_STRUCTURE_OR_RISK_REJECTED"
    if revalidate_wait:
        for offset in range(3):
            wait_bar = bars[decision + offset * MINUTE]
            extreme = wait_bar["low"] if direction == 1 else wait_bar["high"]
            if direction * (extreme - stop) <= 0:
                return D(0), "WAIT_STOP_INVALIDATED"
    start = decision + 3 * MINUTE
    raw_open = bars[start]["open"]
    if direction * (raw_open - stop) <= 0:
        return D(0), "DELAYED_ENTRY_STOP_INVALID"
    opening = raw_open + direction * penalty
    if -cash_change(opening, price_cap, direction) > 1000:
        return D(0), "DELAYED_ENTRY_RISK_REJECTED"
    for age in range(hold_minutes):
        bar = bars[start + age * MINUTE]
        low_or_high = bar["low"] if direction == 1 else bar["high"]
        if direction * (low_or_high - stop) <= 0:
            stop_mark = min(bar["open"], stop) if direction == 1 else max(bar["open"], stop)
            return cash_change(opening, stop_mark - direction * penalty, direction), "CLOSED"
    return cash_change(opening, bars[start + hold_minutes * MINUTE]["open"] - direction * penalty, direction), "CLOSED"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("result", "earlier", "later", "output"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    result = json.loads(args.result.read_text())
    protocol = Path(__file__).with_name("protocol.json")
    assert sha256(protocol.read_bytes()).hexdigest() == result["protocol_sha256"]
    for input_path in (args.earlier, args.later):
        assert sha256(input_path.read_bytes()).hexdigest() == result["source_sha256"][str(input_path)]
    earlier, later = source(args.earlier), source(args.later)
    samples, outcomes = [], []
    for row in result["training"]:
        at = datetime.fromisoformat(row["decision_at"])
        assert at.date().isoformat() <= "2026-09-22"
        features = prior_features(earlier, at)
        np.testing.assert_allclose(features, row["features"], rtol=0, atol=1e-12)
        pair = [earlier_path(earlier, at, side) for side in (1, -1)]
        for (net, status), side in zip(pair, ("long", "short")):
            assert D(row[side]["net"]) == net and row[side]["status"] == status
        samples.append(features)
        outcomes.append([float(value[0]) for value in pair])
    x = np.array(samples)
    mean = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale == 0] = 1
    design = np.column_stack((np.ones(len(x)), (x - mean) / scale))
    ridge_rows = np.column_stack((np.zeros(6), (len(x) ** 0.5) * np.eye(6)))
    beta = np.linalg.lstsq(np.vstack((design, ridge_rows)), np.vstack((outcomes, np.zeros((6, 2)))), rcond=None)[0]
    np.testing.assert_allclose(beta[0], result["model"]["intercept"], rtol=0, atol=1e-10)
    np.testing.assert_allclose(beta[1:], result["model"]["slopes"], rtol=0, atol=1e-10)
    predictions = []
    for half in ("first", "later"):
        rows = result["arms"][f"{half}/ridge/0"]["rows"]
        stress = result["arms"][f"{half}/ridge/1"]["rows"]
        for row, stressed in zip(rows, stress, strict=True):
            at = datetime.fromisoformat(row["decision_at"])
            assert at.date().isoformat() >= "2026-09-23"
            rebuilt = np.concatenate(([1], (np.array(prior_features(later, at)) - mean) / scale)) @ beta
            for state in (row, stressed):
                np.testing.assert_allclose(
                    rebuilt, [state["predicted_long_net"], state["predicted_short_net"]], rtol=0, atol=1e-10
                )
                assert max(rebuilt) < 0 and state["status"] == "PREDICTED_NONPOSITIVE"
            predictions.append(rebuilt.tolist())
    assert len(samples) == 1134 and len(predictions) == 616
    assert not result["qualifies_only_for_new_forward_study"] and not result["activation_allowed"]
    output = {
        "status": "ACCEPT_NEGATIVE_RESEARCH_DIAGNOSTIC_ONLY",
        "training_decisions": len(samples),
        "training_outcomes_recomputed": len(outcomes) * 2,
        "evaluation_decisions_recomputed": len(predictions),
        "max_later_predicted_net_cny": np.max(predictions, axis=0).tolist(),
        "checks": [
            "source hashes",
            "prior bar inputs",
            "independent fee and stop labels",
            "training-only standardization",
            "augmented least squares equivalence",
            "same predictions at greater costs",
        ],
        "qualification": False,
        "production_writes": 0,
        "reviewer_model": "NOT_EXPOSED",
        "reviewer_reasoning_effort": "NOT_EXPOSED",
    }
    args.output.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output))


if __name__ == "__main__":
    main()
