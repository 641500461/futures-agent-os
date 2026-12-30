"""Frozen earlier-only ridge diagnostic. Local inputs, no production access."""

from __future__ import annotations
import csv
import hashlib
import json
import sys
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "candidate-proposal-fix"))
from lh_minute_replay import load, PROTOCOL as SOURCE_PROTOCOL  # noqa: E402 - sibling evidence directory added above

SPEC = json.loads((HERE / "protocol.json").read_text())
C = SPEC["cost"]
T = D(C["tick"])
M = D(C["multiplier"])
CAP = D(C["risk_cap_cny"])
ROOT = Path(".runtime/pork-imbalance-20261201")


def fees(a, b):
    return M * (a * D(C["open_rate"]) + b * D(C["close_today_rate"]))


def net(a, b, side):
    return M * side * (b - a) - fees(a, b)


def features(phase, volumes, index):
    assert index >= 15
    last = phase[index - 15 : index]
    five = last[-5:]
    close = D(last[-1].close)
    high, low = max(b.high for b in last), min(b.low for b in last)
    v15 = sum(volumes[index - 15 : index]) / D(15)
    v5 = sum(volumes[index - 5 : index]) / D(5)
    return [
        float((close - five[0].open) / T),
        float((close - last[0].open) / T),
        float(D(max(b.high for b in five) - min(b.low for b in five)) / T),
        float(D(high - low) / T),
        float(2 * (close - low) / D(high - low) - 1) if high > low else 0.0,
        float(v5 / v15 - 1) if v15 else 0.0,
    ]


def opportunities(days, volumes):
    rows = []
    for day, phases in days.items():
        for phase in phases:
            volume = [volumes[b.start] for b in phase]
            for index in range(0, len(phase), 10):
                if index < 15 or index + 13 >= len(phase):
                    continue
                rows.append(
                    dict(
                        day=day,
                        decision_at=phase[index].start.isoformat(),
                        features=features(phase, volume, index),
                        phase=phase,
                        index=index,
                    )
                )
    return rows


def simulate(row, side, extra=0):
    phase, index = row["phase"], row["index"]
    last = phase[index - 5 : index]
    penalty = T * (2 + extra)
    stop = D(min(b.low for b in last)) - T if side == 1 else D(max(b.high for b in last)) + T
    decision_close = D(phase[index - 1].close)
    planned = decision_close + side * penalty
    base = dict(side=side, stop=stop, entry=None, exit=None, net=D(0), decision_at=row["decision_at"])
    if side * (decision_close - stop) <= 0 or -net(planned, stop - side * penalty, side) > CAP:
        return dict(base, status="CURRENT_STRUCTURE_OR_RISK_REJECTED")
    entry_index = index + 3
    opening = D(phase[entry_index].open)
    entry = opening + side * penalty
    risk = -net(entry, stop - side * penalty, side)
    base.update(entry=entry, entry_at=phase[entry_index].start.isoformat(), initial_modelled_loss=risk)
    if side * (opening - stop) <= 0 or side * (entry - stop) <= 0:
        return dict(base, status="DELAYED_ENTRY_STOP_INVALID")
    if risk > CAP:
        return dict(base, status="DELAYED_ENTRY_RISK_REJECTED")
    exit_index = index + 13
    for j in range(entry_index, exit_index):
        b = phase[j]
        if D(b.low) <= stop if side == 1 else D(b.high) >= stop:
            mark = min(D(b.open), stop) if side == 1 else max(D(b.open), stop)
            reason = "STOP"
            exit_index = j
            break
    else:
        mark = D(phase[exit_index].open)
        reason = "STOP_GAP_AT_TIME" if side * (mark - stop) <= 0 else "TIME"
    exit_ = mark - side * penalty
    return dict(
        base,
        status="CLOSED",
        exit=exit_,
        exit_at=phase[exit_index].start.isoformat(),
        reason=reason,
        net=net(entry, exit_, side),
    )


def fit(x, y):
    """mean((y-intercept-Xbeta)^2)+lambda||beta||², no intercept penalty."""
    mean = x.mean(axis=0)
    std = x.std(axis=0)
    std = np.where(std == 0, 1.0, std)
    z = (x - mean) / std
    intercept = y.mean(axis=0)
    beta = np.linalg.solve(z.T @ z / len(x) + SPEC["lambda"] * np.eye(x.shape[1]), z.T @ (y - intercept) / len(x))
    return dict(mean=mean.tolist(), std=std.tolist(), intercept=intercept.tolist(), slopes=beta.tolist())


def predict(model, x):
    return (np.asarray(x) - model["mean"]) / model["std"] @ np.asarray(model["slopes"]) + model["intercept"]


def choose(pred):
    return (1 if pred[0] >= pred[1] else -1) if max(pred) > 0 else 0


def summary(rows):
    total = peak = draw = D(0)
    closed = [r for r in rows if r["status"] == "CLOSED"]
    for r in closed:
        total += r["net"]
        peak = max(peak, total)
        draw = max(draw, peak - total)
    return dict(
        slots=len(rows),
        status_counts=dict(Counter(r["status"] for r in rows)),
        closed=len(closed),
        net_cny=total,
        realized_drawdown_cny=draw,
        wins=sum(r["net"] > 0 for r in closed),
        gross_closed_before_fees_cny=sum((M * r["side"] * (r["exit"] - r["entry"]) for r in closed), D(0)),
        fees_cny=sum((fees(r["entry"], r["exit"]) for r in closed), D(0)),
    )


def evaluate(rows, predictions, arm, extra):
    results = []
    free = None
    for row, pred in zip(rows, predictions):
        side = choose(pred) if arm == "ridge" else (1 if arm == "always_long" else -1)
        base = dict(
            day=row["day"],
            decision_at=row["decision_at"],
            features=row["features"],
            predicted_long_net=float(pred[0]),
            predicted_short_net=float(pred[1]),
            side=side,
            net=D(0),
        )
        if not side:
            results.append(dict(base, status="PREDICTED_NONPOSITIVE"))
            continue
        if free is not None and row["decision_at"] <= free:
            results.append(dict(base, status="POSITION_OR_PENDING_INTENT_OPEN"))
            continue
        trade = simulate(row, side, extra)
        results.append(dict(base, **{k: v for k, v in trade.items() if k not in ("side", "decision_at")}))
        if trade["status"] == "CLOSED":
            free = trade["exit_at"]
    return dict(summary=summary(results), rows=results)


def read_source(path):
    days, rejected = load(path, json.loads(SOURCE_PROTOCOL.read_text()))
    volumes = {}
    for r in csv.DictReader(path.open()):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        stamp = datetime.fromtimestamp(int(r["datetime"]) // 10**9, timezone.utc).astimezone(ZoneInfo("Asia/Shanghai"))
        volume = D(r["volume"])
        assert volume.is_finite() and volume >= 0
        volumes[stamp] = volume
    return days, volumes, rejected


def audit():
    earlier = ROOT / "lh2701-earlier-minutes.csv"
    later = ROOT / "lh2701-serial-1m.csv"
    early, ve, re = read_source(earlier)
    recent, vr, rr = read_source(later)
    early = {d: p for d, p in early.items() if SPEC["train_dates"][0] <= d <= SPEC["train_dates"][1]}
    recent = {d: p for d, p in recent.items() if SPEC["evaluation_dates"][0] <= d <= SPEC["evaluation_dates"][1]}
    assert len(early) == 81 and len(recent) == 44 and max(early) < min(recent)
    training = opportunities(early, ve)
    evaluation = opportunities(recent, vr)
    x = np.array([r["features"] for r in training])
    labels = []
    trainlog = []
    for r in training:
        pair = [simulate(r, side) for side in (1, -1)]
        labels.append([float(t["net"]) for t in pair])
        trainlog.append(
            dict(day=r["day"], decision_at=r["decision_at"], features=r["features"], long=pair[0], short=pair[1])
        )
    model = fit(x, np.asarray(labels))
    predictions = predict(model, np.asarray([r["features"] for r in evaluation]))
    dates = list(recent)
    periods = {"first": dates[:22], "later": dates[22:]}
    arms = {}
    for segment, chosen in periods.items():
        indices = [i for i, r in enumerate(evaluation) if r["day"] in chosen]
        subset = [evaluation[i] for i in indices]
        pred = predictions[indices]
        for arm in ("ridge", "always_long", "always_short"):
            for extra in (0, 1):
                arms[f"{segment}/{arm}/{extra}"] = evaluate(subset, pred, arm, extra)
    qualifies = all(
        arms[f"{period}/ridge/{extra}"]["summary"]["closed"] >= 20
        and arms[f"{period}/ridge/{extra}"]["summary"]["net_cny"] > 0
        for period in periods
        for extra in (0, 1)
    )
    return dict(
        protocol_sha256=hashlib.sha256((HERE / "protocol.json").read_bytes()).hexdigest(),
        activation_allowed=False,
        qualifies_only_for_new_forward_study=qualifies,
        source_sha256={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (earlier, later)},
        training_dates=list(early),
        evaluation_periods=periods,
        earlier_exclusions=re,
        recent_exclusions=rr,
        training_rows=len(training),
        training_side_outcomes=2 * len(training),
        model=model,
        training=trainlog,
        arms=arms,
        requested_route="GPT-6.1 Sol/medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
        limits=[
            "Earlier-only fit, later chronological validation but historically inspected archive; no prospective/blind evidence.",
            "Linear fitted net is an empirical estimate, not calibrated expected return or proof of direction.",
            "Training paired opportunities may overlap; effective independent sample smaller than row count.",
            "Finalized trade bars assume timely publication; spread/adverse ticks are assumptions, not L1 fills.",
            "1000initial risk assumption does not cap realized gap loss or reconstruct historical available risk.",
            "Constant current governed fee used historically; no live owner/rule/mandate admission.",
            "Stress uses same predictions but risk rejection and holding paths change admitted population.",
        ],
    )


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def compact(full, full_sha):
    out = {k: v for k, v in full.items() if k not in ("training", "arms")}
    out["arms"] = {
        k: dict(summary=v["summary"], row_count=len(v["rows"]), outcome_path_sha256=fingerprint(v["rows"]))
        for k, v in full["arms"].items()
    }
    out["training_matrix_sha256"] = fingerprint(full["training"])
    out["local_only_full_result"] = dict(
        path=str(ROOT / "lh-ridge-full-result.json"),
        sha256=full_sha,
        privacy="Complete provider-derived row matrix retained locally only, never repository evidence.",
    )
    out["reproduction_commands"] = [
        ".venv/bin/python evidence/arch-008/2026-12-01/lh-walk-forward-discovery/replay.py",
        ".venv/bin/python -m pytest -q evidence/arch-008/2026-12-01/lh-walk-forward-discovery/test_replay.py",
    ]
    return out


if __name__ == "__main__":
    out = audit()
    serialized = json.dumps(out, indent=2, default=str) + "\n"
    local = ROOT / "lh-ridge-full-result.json"
    local.write_text(serialized)
    small = compact(out, hashlib.sha256(serialized.encode()).hexdigest())
    (HERE / "result.json").write_text(json.dumps(small, indent=2, default=str) + "\n")
    print("training_rows", out["training_rows"], "intercepts", out["model"]["intercept"])
    for k, v in out["arms"].items():
        print(k, json.dumps(v["summary"], default=str))
    print("qualifies_only_for_new_forward_study", out["qualifies_only_for_new_forward_study"])
