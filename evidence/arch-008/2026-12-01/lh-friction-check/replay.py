"""Fixed friction-only ablation; full provider rows remain local."""

import csv
import hashlib
import importlib.util
import json
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path(".runtime/pork-imbalance-20261201")
spec = importlib.util.spec_from_file_location(
    "ridge_friction_parent", HERE.parent / "lh-walk-forward-discovery/replay.py"
)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
P = json.loads((HERE / "protocol.json").read_text())
T = D(5)
NS = 10**9
assert hashlib.sha256((m.HERE / "protocol.json").read_bytes()).hexdigest() == P["frozen_parent_sha256"]


def valid(row, key, size):
    try:
        p, q = D(row[key]), D(row[size])
    except Exception:
        return None
    return p if p.is_finite() and q.is_finite() and p > 0 and p % T == 0 and q >= 1 else None


def tick_source(path):
    days = defaultdict(list)
    prior = 0
    seqprior = None
    gaps = 0
    count = 0
    for r in csv.DictReader(path.open()):
        event, seq = int(r["datetime"]), int(r["id"])
        assert event > prior and (seqprior is None or seq > seqprior)
        if seqprior is not None:
            gaps += seq - seqprior - 1
        prior, seqprior = event, seq
        count += 1
        day = datetime.fromtimestamp(event // NS, timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        days[day].append((event, valid(r, "bid_price1", "bid_volume1"), valid(r, "ask_price1", "ask_volume1"), seq))
    return days, dict(raw_rows=count, sequence_gaps=gaps)


def nano(dt):
    return int(dt.timestamp()) * NS


def tick_trade(row, quotes, side, adverse):
    phase, i = row["phase"], row["index"]
    past = phase[i - 5 : i]
    stop = D(min(b.low for b in past)) - T if side == 1 else D(max(b.high for b in past)) + T
    penalty = T * adverse
    close = D(phase[i - 1].close)
    planned = close + side * T * (1 + adverse)
    base = dict(
        side=side,
        decision_at=row["decision_at"],
        stop=stop,
        entry=None,
        exit=None,
        net=D(0),
        unavailable_entry_quotes=0,
        unavailable_liquidations=0,
    )
    if side * (close - stop) <= 0 or -m.net(planned, stop - side * penalty, side) > 1000:
        return dict(base, status="CURRENT_STRUCTURE_OR_RISK_REJECTED")
    target = nano(phase[i + 3].start)
    end = nano(phase[-1].start) + 60 * NS
    time_exit = nano(phase[i + 13].start)
    index = bisect_left([q[0] for q in quotes], target)
    while index < len(quotes) and quotes[index][0] <= target + 30 * NS:
        event, bid, ask, seq = quotes[index]
        if bid is not None and ask is not None and bid < ask:
            break
        base["unavailable_entry_quotes"] += 1
        index += 1
    else:
        return dict(base, status="ENTRY_UNAVAILABLE")
    event, bid, ask, seq = quotes[index]
    entry = (ask if side == 1 else bid) + side * penalty
    liquidation = bid if side == 1 else ask
    risk = -m.net(entry, stop - side * penalty, side)
    base.update(entry_ns=event, entry_id=seq, entry=entry, initial_modelled_loss=risk)
    if side * (liquidation - stop) <= 0:
        return dict(base, status="DELAYED_ENTRY_STOP_INVALID")
    if risk > 1000:
        return dict(base, status="DELAYED_ENTRY_RISK_REJECTED")
    for event, bid, ask, seq in quotes[index + 1 :]:
        if event >= end:
            break
        px = bid if side == 1 else ask
        if px is None:
            base["unavailable_liquidations"] += 1
            if "first_unavailable_liquidation_ns" not in base:
                base["first_unavailable_liquidation_ns"] = event
            continue
        if side * (px - stop) <= 0:
            reason = "STOP"
        elif event >= time_exit:
            reason = "TIME"
        else:
            continue
        exit_ = px - side * penalty
        return dict(
            base,
            status="CLOSED",
            exit_ns=event,
            exit_id=seq,
            observed_liquidation=px,
            exit=exit_,
            reason=reason,
            net=m.net(entry, exit_, side),
        )
    return dict(base, status="UNRESOLVED", reason="NO_PRICED_EXIT_BEFORE_PHASE_END")


def evaluate(rows, predictions, extra, quote_days=None):
    log = []
    opened = set()
    halted = False
    for row, pred in zip(rows, predictions):
        side = m.choose(pred)
        base = dict(
            day=row["day"],
            decision_at=row["decision_at"],
            features=row["features"],
            predicted_long_net=float(pred[0]),
            predicted_short_net=float(pred[1]),
            side=side,
            net=D(0),
        )
        if halted:
            log.append(dict(base, status="HALTED_AFTER_UNRESOLVED"))
            continue
        if row["day"] in opened:
            log.append(dict(base, status="DAILY_RESEARCH_OPEN_CAP"))
            continue
        if not side:
            log.append(dict(base, status="PREDICTED_NONPOSITIVE"))
            continue
        t = m.simulate(row, side, extra) if quote_days is None else tick_trade(row, quote_days[row["day"]], side, extra)
        log.append(dict(base, **{k: v for k, v in t.items() if k not in ("side", "decision_at")}))
        if t["status"] in ("CLOSED", "UNRESOLVED"):
            opened.add(row["day"])
        halted = t["status"] == "UNRESOLVED"
    summary = m.summary(log)
    summary["unavailable_entry_quotes"] = sum(r.get("unavailable_entry_quotes", 0) for r in log)
    summary["unavailable_liquidations"] = sum(r.get("unavailable_liquidations", 0) for r in log)
    return dict(summary=summary, rows=log)


def audit():
    early, ve, _ = m.read_source(ROOT / "lh2701-earlier-minutes.csv")
    late, vl, _ = m.read_source(ROOT / "lh2701-serial-1m.csv")
    early = {d: p for d, p in early.items() if "2026-06-01" <= d <= "2026-09-22"}
    late = {d: p for d, p in late.items() if "2026-09-23" <= d <= "2026-12-01"}
    assert len(early) == 81 and len(late) == 44 and max(early) < min(late)
    train = m.opportunities(early, ve)
    later = m.opportunities(late, vl)
    x = np.array([r["features"] for r in train])
    xlate = np.array([r["features"] for r in later])
    models = {}
    training = {}
    predictions = {}
    dates = list(late)
    periods = {"first": dates[:22], "later": dates[22:]}
    minute = {}
    for name, extra in P["minute_fits"].items():
        labels = []
        log = []
        for r in train:
            pair = [m.simulate(r, s, extra) for s in (1, -1)]
            labels.append([float(t["net"]) for t in pair])
            log.append(
                dict(day=r["day"], decision_at=r["decision_at"], features=r["features"], long=pair[0], short=pair[1])
            )
        model = m.fit(x, np.array(labels))
        pred = m.predict(model, xlate)
        models[name] = model
        training[name] = log
        predictions[name] = pred
        for period, days in periods.items():
            ids = [i for i, r in enumerate(later) if r["day"] in days]
            minute[f"{name}/{period}"] = evaluate([later[i] for i in ids], pred[ids], extra)
    ticks, coverage = tick_source(ROOT / "lh2701-backtest-ticks.csv")
    tdates = [d for d in dates if "2026-11-12" <= d <= "2026-12-01"]
    assert len(tdates) == 14
    tperiods = {"first": tdates[:7], "later": tdates[7:]}
    tick = {}
    for period, days in tperiods.items():
        ids = [i for i, r in enumerate(later) if r["day"] in days]
        for adverse in (0, 1):
            tick[f"{period}/{adverse}"] = evaluate(
                [later[i] for i in ids], predictions["near_1tick"][ids], adverse, ticks
            )
    possible = all(
        minute[f"near_1tick/{p}"]["summary"]["closed"] >= 5 and minute[f"near_1tick/{p}"]["summary"]["net_cny"] > 0
        for p in periods
    ) and all(
        a["summary"]["closed"] >= 5
        and a["summary"]["net_cny"] > 0
        and not a["summary"]["status_counts"].get("UNRESOLVED")
        for a in tick.values()
    )
    return dict(
        protocol_sha256=hashlib.sha256((HERE / "protocol.json").read_bytes()).hexdigest(),
        activation_allowed=False,
        qualifies_only_for_separate_forward_study=possible,
        requested_route="GPT-6.1 Sol/medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
        input_sha256={
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [
                m.HERE / "replay.py",
                ROOT / "lh2701-earlier-minutes.csv",
                ROOT / "lh2701-serial-1m.csv",
                ROOT / "lh2701-backtest-ticks.csv",
            ]
        },
        training_days=len(early),
        training_slots=len(train),
        evaluation_days=len(late),
        minute_periods=periods,
        tick_periods=tperiods,
        tick_coverage=coverage,
        models=models,
        training=training,
        minute=minute,
        tick=tick,
        limits=[
            "Book plus fees only; no historical dynamic limit bands/owner/queue parity for full14days.",
            "Daily oneopen cap is conservative research restriction, not assertion of cumulative current owner enforcement.",
            "Pending3minute stop touches do not cancel if endpoint recovers; unchanged parent limitation.",
            "0tick feesonly arm optimistic, never promotion evidence;1tick trade-bar crossing still assumption.",
            "Historical event time stands in for actual localavailability; one displayedlot is not actualfill proof.",
            "Stress preserves near-model predictions but stop/risk/fill populations can change.",
        ],
    )


def compact(full, fullsha):
    out = {k: v for k, v in full.items() if k not in ("training", "minute", "tick")}
    out["training_sha256"] = {k: m.fingerprint(v) for k, v in full["training"].items()}
    for group in ("minute", "tick"):
        out[group] = {
            k: dict(summary=v["summary"], rows=len(v["rows"]), outcome_path_sha256=m.fingerprint(v["rows"]))
            for k, v in full[group].items()
        }
    out["local_only_full_result"] = dict(path=str(ROOT / "lh-friction-full-result.json"), sha256=fullsha)
    out["reproduction"] = [
        ".venv/bin/python evidence/arch-008/2026-12-01/lh-friction-check/replay.py",
        ".venv/bin/python -m pytest -q evidence/arch-008/2026-12-01/lh-friction-check/test_replay.py",
    ]
    return out


if __name__ == "__main__":
    out = audit()
    raw = json.dumps(out, indent=2, default=str) + "\n"
    (ROOT / "lh-friction-full-result.json").write_text(raw)
    (HERE / "result.json").write_text(
        json.dumps(compact(out, hashlib.sha256(raw.encode()).hexdigest()), indent=2, default=str) + "\n"
    )
    for group in ("minute", "tick"):
        for k, v in out[group].items():
            print(group, k, json.dumps(v["summary"], default=str))
    print("qualifies_only_for_separate_forward_study", out["qualifies_only_for_separate_forward_study"])
