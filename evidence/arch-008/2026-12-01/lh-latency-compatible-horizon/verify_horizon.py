"""Verify the matched-horizon experiment from the original minute bars."""

from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lh-walk-forward-discovery"))
from verify_earlier_only import earlier_path, prior_features, source  # noqa: E402


def local_universe(bars, dates):
    result = []
    for day in dates:
        for start, end in (("09:00", "10:15"), ("10:30", "11:30"), ("13:30", "15:00")):
            phase = datetime.fromisoformat(f"{day}T{start}+08:00")
            close = datetime.fromisoformat(f"{day}T{end}+08:00")
            for offset in range(20, int((close - phase).total_seconds() // 60), 10):
                slot = phase + timedelta(minutes=offset)
                latest = slot + timedelta(minutes=33)
                if latest < close:
                    assert latest in bars
                    result.append(slot.isoformat())
    return result


def main():
    compact = json.loads((HERE / "result.json").read_text())
    details_path = Path(compact["local_only_full_result"]["path"])
    assert sha256(details_path.read_bytes()).hexdigest() == compact["local_only_full_result"]["sha256"]
    full = json.loads(details_path.read_text())
    assert sha256((HERE / "protocol.json").read_bytes()).hexdigest() == full["protocol_sha256"]
    for path, fingerprint in full["input_sha256"].items():
        assert sha256(Path(path).read_bytes()).hexdigest() == fingerprint
    folder = Path(".runtime/pork-imbalance-20261201")
    earlier = source(folder / "lh2701-earlier-minutes.csv")
    later = source(folder / "lh2701-serial-1m.csv")
    earlier_days = sorted({bar.date().isoformat() for bar in earlier})
    train = local_universe(earlier, earlier_days)
    check = {half: local_universe(later, dates) for half, dates in full["periods"].items()}
    assert len(train) == 648 and sum(map(len, check.values())) == 352
    verdict = {}
    for hold in (10, 30):
        training = full["training"][str(hold)]
        assert [row["decision_at"] for row in training] == train
        x, y = [], []
        training_status = Counter()
        for row in training:
            at = datetime.fromisoformat(row["decision_at"])
            x.append(prior_features(earlier, at))
            pair = [earlier_path(earlier, at, sign, 5, hold, revalidate_wait=True) for sign in (1, -1)]
            for (amount, status), side in zip(pair, ("long", "short"), strict=True):
                assert Decimal(row[side]["net"]) == amount and row[side]["status"] == status
                training_status[status] += 1
            y.append([float(item[0]) for item in pair])
        xx = np.asarray(x)
        mean, std = xx.mean(axis=0), xx.std(axis=0)
        std[std == 0] = 1
        designs = np.c_[np.ones(len(xx)), (xx - mean) / std]
        ridge = np.c_[np.zeros(6), (len(xx) ** 0.5) * np.eye(6)]
        beta = np.linalg.lstsq(np.vstack((designs, ridge)), np.vstack((y, np.zeros((6, 2)))), rcond=None)[0]
        np.testing.assert_allclose(beta[1:], full["models"][str(hold)]["slopes"], rtol=0, atol=1e-10)
        np.testing.assert_allclose(beta[0], full["models"][str(hold)]["intercept"], rtol=0, atol=1e-10)
        maximum = np.array([-np.inf, -np.inf])
        for half, slots in check.items():
            first = full["minute"][f"{hold}/{half}/0"]["rows"]
            stress = full["minute"][f"{hold}/{half}/1"]["rows"]
            assert slots == [row["decision_at"] for row in first]
            for base, stressed, slot in zip(first, stress, slots, strict=True):
                at = datetime.fromisoformat(slot)
                prediction = np.r_[1, (np.asarray(prior_features(later, at)) - mean) / std] @ beta
                maximum = np.maximum(maximum, prediction)
                for row in (base, stressed):
                    assert row["status"] == "PREDICTED_NONPOSITIVE"
                    np.testing.assert_allclose(
                        prediction, [row["predicted_long_net"], row["predicted_short_net"]], rtol=0, atol=1e-10
                    )
        assert max(maximum) < 0
        verdict[str(hold)] = {
            "training_direction_paths": len(train) * 2,
            "training_path_states": training_status,
            "peak_predicted_net_cny": maximum.tolist(),
            "positive_predictions": 0,
        }
    assert not full["activation_allowed"] and not full["contenders_for_L1"]
    assert full["L1_validation_status"] == "NOT_REACHED_NO_MINUTE_CONTENDER"
    result = {
        "status": "ACCEPT_NEGATIVE_HORIZON_DIAGNOSTIC_ONLY",
        "common_training_slots": len(train),
        "common_evaluation_slots": sum(map(len, check.values())),
        "horizons": verdict,
        "activation_allowed": False,
        "production_writes": 0,
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
    }
    (HERE / "independent-review.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
