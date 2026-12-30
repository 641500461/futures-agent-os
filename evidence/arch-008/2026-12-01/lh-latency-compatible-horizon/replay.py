"""Predeclared10/30minute matched-universe latency diagnostic; localonly."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from decimal import Decimal as D
from bisect import bisect_left
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path(".runtime/pork-imbalance-20261201")
NS = 10**9
T = D(5)
spec = importlib.util.spec_from_file_location("horizon_friction_helpers", HERE.parent / "lh-friction-check/replay.py")
f = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = f
spec.loader.exec_module(f)
m = f.m
P = json.loads((HERE / "protocol.json").read_text())


def universe(days, volumes):
    return [r for r in m.opportunities(days, volumes) if r["index"] + 33 < len(r["phase"])]


def plan(row, side, extra):
    p, i = row["phase"], row["index"]
    past = p[i - 5 : i]
    stop = D(min(b.low for b in past)) - T if side == 1 else D(max(b.high for b in past)) + T
    penalty = T * (1 + extra)
    close = D(p[i - 1].close)
    planned = close + side * penalty
    if side * (close - stop) <= 0 or -m.net(planned, stop - side * penalty, side) > 1000:
        return stop, penalty, "CURRENT_STRUCTURE_OR_RISK_REJECTED"
    if any((D(b.low) <= stop if side == 1 else D(b.high) >= stop) for b in p[i : i + 3]):
        return stop, penalty, "WAIT_STOP_INVALIDATED"
    return stop, penalty, None


def simulate(row, side, hold, extra=0):
    assert hold in (10, 30) and row["index"] + 33 < len(row["phase"])
    p, i = row["phase"], row["index"]
    stop, penalty, reject = plan(row, side, extra)
    base = dict(day=row["day"], decision_at=row["decision_at"], side=side, stop=stop, entry=None, exit=None, net=D(0))
    if reject:
        return dict(base, status=reject)
    opening = D(p[i + 3].open)
    entry = opening + side * penalty
    risk = -m.net(entry, stop - side * penalty, side)
    base.update(entry=entry, entry_at=p[i + 3].start.isoformat(), initial_modelled_loss=risk)
    if side * (opening - stop) <= 0:
        return dict(base, status="DELAYED_ENTRY_STOP_INVALID")
    if risk > 1000:
        return dict(base, status="DELAYED_ENTRY_RISK_REJECTED")
    last = i + 3 + hold
    for j in range(i + 3, last):
        b = p[j]
        if D(b.low) <= stop if side == 1 else D(b.high) >= stop:
            mark = min(D(b.open), stop) if side == 1 else max(D(b.open), stop)
            last = j
            reason = "STOP"
            break
    else:
        mark = D(p[last].open)
        reason = "STOP_GAP_AT_TIME" if side * (mark - stop) <= 0 else "TIME"
    exit_ = mark - side * penalty
    return dict(
        base,
        status="CLOSED",
        exit_at=p[last].start.isoformat(),
        exit=exit_,
        reason=reason,
        net=m.net(entry, exit_, side),
    )


def evaluate(rows, pred, hold, extra=0, ticks=None):
    opened = set()
    halted = False
    out = []
    for r, pr in zip(rows, pred):
        side = m.choose(pr)
        base = dict(
            day=r["day"],
            decision_at=r["decision_at"],
            features=r["features"],
            predicted_long_net=float(pr[0]),
            predicted_short_net=float(pr[1]),
            side=side,
            net=D(0),
        )
        if halted:
            out.append(dict(base, status="HALTED_AFTER_UNRESOLVED"))
            continue
        if r["day"] in opened:
            out.append(dict(base, status="DAILY_RESEARCH_OPEN_CAP"))
            continue
        if not side:
            out.append(dict(base, status="PREDICTED_NONPOSITIVE"))
            continue
        trade = simulate(r, side, hold, extra) if ticks is None else tick_trade(r, ticks[r["day"]], side, hold, extra)
        out.append(dict(base, **{k: v for k, v in trade.items() if k not in ("day", "decision_at", "side")}))
        if trade["status"] in ("CLOSED", "UNRESOLVED"):
            opened.add(r["day"])
        halted = trade["status"] == "UNRESOLVED"
    return dict(summary=m.summary(out), rows=out)


def tick_trade(row, quotes, side, hold, adverse):
    p, i = row["phase"], row["index"]
    past = p[i - 5 : i]
    stop = D(min(b.low for b in past)) - T if side == 1 else D(max(b.high for b in past)) + T
    base = dict(day=row["day"], decision_at=row["decision_at"], side=side, stop=stop, entry=None, exit=None, net=D(0))
    close = D(p[i - 1].close)
    penalty = T * adverse
    planned = close + side * T * (1 + adverse)
    if side * (close - stop) <= 0 or -m.net(planned, stop - side * penalty, side) > 1000:
        return dict(base, status="CURRENT_STRUCTURE_OR_RISK_REJECTED")
    decision, target, end = f.nano(p[i].start), f.nano(p[i + 3].start), f.nano(p[-1].start) + 60 * NS
    times = [q[0] for q in quotes]
    index = bisect_left(times, target)
    while index < len(quotes) and quotes[index][0] <= target + 30 * NS:
        event, bid, ask, seq = quotes[index]
        if bid is not None and ask is not None and bid < ask:
            break
        index += 1
    else:
        return dict(base, status="ENTRY_UNAVAILABLE")
    event, bid, ask, seq = quotes[index]
    if ask - bid > T:
        return dict(base, status="ENTRY_SPREAD_REJECTED")
    wait = quotes[bisect_left(times, decision) : index]
    if not wait:
        return dict(base, status="WAIT_REVALIDATION_UNAVAILABLE")
    for q in wait:
        price = q[1] if side == 1 else q[2]
        if price is None:
            return dict(base, status="WAIT_REVALIDATION_UNAVAILABLE")
        if side * (price - stop) <= 0:
            return dict(base, status="WAIT_STOP_INVALIDATED")
    liquidation = bid if side == 1 else ask
    entry = (ask if side == 1 else bid) + side * penalty
    risk = -m.net(entry, stop - side * penalty, side)
    if side * (liquidation - stop) <= 0:
        return dict(base, status="DELAYED_ENTRY_STOP_INVALID")
    if risk > 1000:
        return dict(base, status="DELAYED_ENTRY_RISK_REJECTED")
    base.update(entry=entry, entry_ns=event, entry_id=seq, initial_modelled_loss=risk, missing_liquidations=0)
    for event, bid, ask, seq in quotes[index + 1 :]:
        if event >= end:
            break
        px = bid if side == 1 else ask
        if px is None:
            base["missing_liquidations"] += 1
            continue
        if side * (px - stop) <= 0:
            reason = "STOP"
        elif event >= target + hold * 60 * NS:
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
    return dict(base, status="UNRESOLVED", net=None)


def audit():
    early, ve, _ = m.read_source(ROOT / "lh2701-earlier-minutes.csv")
    late, vl, _ = m.read_source(ROOT / "lh2701-serial-1m.csv")
    early = {d: p for d, p in early.items() if "2026-06-01" <= d <= "2026-09-22"}
    late = {d: p for d, p in late.items() if "2026-09-23" <= d <= "2026-12-01"}
    assert len(early) == 81 and len(late) == 44 and max(early) < min(late)
    train = universe(early, ve)
    later = universe(late, vl)
    x = np.array([r["features"] for r in train])
    xl = np.array([r["features"] for r in later])
    dates = list(late)
    periods = {"first": dates[:22], "later": dates[22:]}
    models = {}
    training = {}
    minute = {}
    predictions = {}
    contenders = []
    for hold in P["horizons_minutes"]:
        logs = []
        labels = []
        for r in train:
            pair = [simulate(r, s, hold) for s in (1, -1)]
            labels.append([float(t["net"]) for t in pair])
            logs.append(
                dict(day=r["day"], decision_at=r["decision_at"], features=r["features"], long=pair[0], short=pair[1])
            )
        model = m.fit(x, np.array(labels))
        pred = m.predict(model, xl)
        models[str(hold)] = model
        training[str(hold)] = logs
        predictions[hold] = pred
        for period, chosen in periods.items():
            ids = [i for i, r in enumerate(later) if r["day"] in chosen]
            for extra in (0, 1):
                minute[f"{hold}/{period}/{extra}"] = evaluate([later[i] for i in ids], pred[ids], hold, extra)
        if all(
            minute[f"{hold}/{s}/{e}"]["summary"]["closed"] >= 10 and minute[f"{hold}/{s}/{e}"]["summary"]["net_cny"] > 0
            for s in periods
            for e in (0, 1)
        ):
            contenders.append(hold)
    tick = {}
    tick_coverage = None
    tickperiods = None
    if contenders:
        raw, tick_coverage = f.tick_source(ROOT / "lh2701-backtest-ticks.csv")
        td = [d for d in dates if "2026-11-12" <= d <= "2026-12-01"]
        assert len(td) == 14
        tickperiods = {"first": td[:7], "later": td[7:]}
        for hold in contenders:
            for period, chosen in tickperiods.items():
                ids = [i for i, r in enumerate(later) if r["day"] in chosen]
                for adverse in (0, 1):
                    tick[f"{hold}/{period}/{adverse}"] = evaluate(
                        [later[i] for i in ids], predictions[hold][ids], hold, adverse, raw
                    )
    return dict(
        protocol_sha256=hashlib.sha256((HERE / "protocol.json").read_bytes()).hexdigest(),
        activation_allowed=False,
        contenders_for_L1=contenders,
        L1_validation_status="RUN_CONDITIONALLY_FOR_CONTENDERS" if contenders else "NOT_REACHED_NO_MINUTE_CONTENDER",
        requested_route="GPT-6.1 Sol/medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
        input_sha256={
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [
                ROOT / "lh2701-earlier-minutes.csv",
                ROOT / "lh2701-serial-1m.csv",
                m.HERE / "replay.py",
                f.HERE / "replay.py",
            ]
        },
        training_days=len(early),
        evaluation_days=len(late),
        training_slots=len(train),
        evaluation_slots=len(later),
        periods=periods,
        common_training_universe_sha256=fingerprint([(r["day"], r["decision_at"]) for r in train]),
        common_evaluation_universe_sha256=fingerprint([(r["day"], r["decision_at"]) for r in later]),
        models=models,
        training=training,
        minute=minute,
        tick=tick,
        tick_periods=tickperiods,
        tick_coverage=tick_coverage,
        limits=[
            "Sameuniverse andpre-entrystopvoid forbothhorizons;notisolatedhorizonablationagainstolderdifferentuniverse result.",
            "Posthocnewresearchonpreviouslyinspectedarchive;noactivationorblindOOSclaim.",
            "Finalminuteavailability,constantcurrentfee,assumedcrossingandinitial1000risknotexecutiontruth.",
            "ConditionalL1notrunifnomodelpassesprespecifiedgate;notzeroPnLvalidation.",
        ],
    )


def fingerprint(v):
    return m.fingerprint(v)


def compact(full, sha):
    out = {k: v for k, v in full.items() if k not in ("training", "minute", "tick")}
    out["training_sha256"] = {k: fingerprint(v) for k, v in full["training"].items()}
    for group in ("minute", "tick"):
        out[group] = {
            k: dict(summary=v["summary"], row_count=len(v["rows"]), outcome_path_sha256=fingerprint(v["rows"]))
            for k, v in full[group].items()
        }
    out["local_only_full_result"] = dict(path=str(ROOT / "lh-horizon-full-result.json"), sha256=sha)
    out["reproduction"] = [
        ".venv/bin/python evidence/arch-008/2026-12-01/lh-latency-compatible-horizon/replay.py",
        ".venv/bin/python -m pytest -q evidence/arch-008/2026-12-01/lh-latency-compatible-horizon/test_replay.py",
    ]
    return out


if __name__ == "__main__":
    full = audit()
    raw = json.dumps(full, indent=2, default=str) + "\n"
    (ROOT / "lh-horizon-full-result.json").write_text(raw)
    (HERE / "result.json").write_text(
        json.dumps(compact(full, hashlib.sha256(raw.encode()).hexdigest()), indent=2, default=str) + "\n"
    )
    print("matched slots", full["training_slots"], full["evaluation_slots"])
    for k, a in full["minute"].items():
        print(k, json.dumps(a["summary"], default=str))
    print("L1_validation_status", full["L1_validation_status"])
