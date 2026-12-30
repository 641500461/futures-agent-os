"""Recompute fee ablations with independent linear solve and final path checks."""

import argparse
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lh-walk-forward-discovery"))
from verify_earlier_only import earlier_path, prior_features, source, cash_change  # noqa: E402


def run(full_path, compact_path, output_path):
    full = json.loads(full_path.read_text())
    compact = json.loads(compact_path.read_text())
    assert compact["local_only_full_result"]["sha256"] == sha256(full_path.read_bytes()).hexdigest()
    spec = json.loads((HERE / "protocol.json").read_text())
    assert full["protocol_sha256"] == sha256((HERE / "protocol.json").read_bytes()).hexdigest()
    for path, hashed in full["input_sha256"].items():
        assert sha256(Path(path).read_bytes()).hexdigest() == hashed
    folder = Path(".runtime/pork-imbalance-20261201")
    early = source(folder / "lh2701-earlier-minutes.csv")
    recent = source(folder / "lh2701-serial-1m.csv")
    checks = {}
    verified_predictions = {}
    for key, extra in spec["minute_fits"].items():
        penalty = 5 * (extra + 2)
        rows = full["training"][key]
        x, y = [], []
        for row in rows:
            at = datetime.fromisoformat(row["decision_at"])
            assert at.date().isoformat() <= "2026-09-22"
            point = prior_features(early, at)
            np.testing.assert_allclose(point, row["features"], rtol=0, atol=1e-12)
            result = [earlier_path(early, at, sign, penalty) for sign in (1, -1)]
            for (amount, status), side in zip(result, ("long", "short"), strict=True):
                assert Decimal(row[side]["net"]) == amount and row[side]["status"] == status
            x.append(point)
            y.append([float(t[0]) for t in result])
        x = np.asarray(x)
        means, scales = x.mean(axis=0), x.std(axis=0)
        scales[scales == 0] = 1
        design = np.c_[np.ones(len(x)), (x - means) / scales]
        ridge = np.c_[np.zeros(6), (len(x) ** 0.5) * np.eye(6)]
        beta = np.linalg.lstsq(np.vstack((design, ridge)), np.vstack((y, np.zeros((6, 2)))), rcond=None)[0]
        np.testing.assert_allclose(beta[0], full["models"][key]["intercept"], rtol=0, atol=1e-10)
        np.testing.assert_allclose(beta[1:], full["models"][key]["slopes"], rtol=0, atol=1e-10)
        positives = []
        peak = np.full(2, -np.inf)
        for half in ("first", "later"):
            group = full["minute"][f"{key}/{half}"]
            assert compact["minute"][f"{key}/{half}"]["summary"] == group["summary"]
            for row in group["rows"]:
                at = datetime.fromisoformat(row["decision_at"])
                assert at.date().isoformat() >= "2026-09-23"
                forecast = np.r_[1, (np.asarray(prior_features(recent, at)) - means) / scales] @ beta
                peak = np.maximum(peak, forecast)
                np.testing.assert_allclose(
                    forecast, [row["predicted_long_net"], row["predicted_short_net"]], rtol=0, atol=1e-10
                )
                side = int(np.argmax(forecast)) if max(forecast) > 0 else None
                if side is None:
                    assert row["status"] == "PREDICTED_NONPOSITIVE"
                else:
                    sign = (1, -1)[side]
                    net, status = earlier_path(recent, at, sign, penalty)
                    assert row["status"] == status and Decimal(row["net"]) == net
                    assert status == "CURRENT_STRUCTURE_OR_RISK_REJECTED"
                    current = recent[at - timedelta(minutes=1)]["close"]
                    five = [recent[at - timedelta(minutes=k)] for k in range(1, 6)]
                    stop = min(bar["low"] for bar in five) - 5 if sign == 1 else max(bar["high"] for bar in five) + 5
                    rejected_loss = -cash_change(current + sign * penalty, stop - sign * penalty, sign)
                    assert rejected_loss > 1000
                    positives.append(
                        {
                            "at": at.isoformat(),
                            "direction": ("LONG", "SHORT")[side],
                            "predicted_cny": float(forecast[side]),
                            "initial_loss_cny": str(rejected_loss),
                        }
                    )
                if key == "near_1tick":
                    verified_predictions[row["decision_at"]] = forecast
        checks[key] = {
            "training_direction_outcomes_recomputed": 2 * len(rows),
            "prediction_peaks_cny": peak.tolist(),
            "positive_but_rejected": positives,
        }
    for group in full["tick"].values():
        assert group["summary"]["closed"] == 0
        for row in group["rows"]:
            np.testing.assert_allclose(
                verified_predictions[row["decision_at"]],
                [row["predicted_long_net"], row["predicted_short_net"]],
                rtol=0,
                atol=1e-10,
            )
            assert row["status"] == "PREDICTED_NONPOSITIVE"
    assert not full["qualifies_only_for_separate_forward_study"] and not full["activation_allowed"]
    assert {k: len(v["positive_but_rejected"]) for k, v in checks.items()} == {
        "original_2ticks": 0,
        "near_1tick": 0,
        "optimistic_0ticks": 1,
    }
    output_path.write_text(
        json.dumps(
            {
                "status": "ACCEPT_RESEARCH_DIAGNOSTIC_ONLY",
                "checks": checks,
                "evaluation_slots_per_fit": len(verified_predictions),
                "qualification": False,
                "production_writes": 0,
                "actual_model": "NOT_EXPOSED",
                "actual_reasoning_effort": "NOT_EXPOSED",
            },
            indent=2,
        )
        + "\n"
    )
    print(json.dumps(checks))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("full", "compact", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    run(args.full, args.compact, args.output)
