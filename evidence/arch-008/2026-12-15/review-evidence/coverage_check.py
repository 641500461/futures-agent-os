"""Descriptive, isolated diagnostic only. No strategy or execution port."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal as D
from argparse import ArgumentParser
import json
from pathlib import Path
from sqlalchemy import text, create_engine
from futures_agent_os.agent_orchestration.research_model_view import simulation_model_summary
from futures_agent_os.agent_orchestration.strategy_data_requirements import DataRequirement, _quote_suffix_facts
from futures_agent_os.agent_orchestration.lh_deterministic_entry import _fee
from futures_agent_os.agent_orchestration.arch_experts import _validate_output
from observe import FIRST, LAST, SCOPE, CONTRACTS, PREVIOUS_END

dt = datetime.fromisoformat
DELAYS = ("0", "120", "180", "240")
KEYS = ("instrument", "account_id", "decision_scope", "trading_date", "session", "phase_start", "phase_end")


def group_id(s):
    return tuple(s[k] for k in KEYS)


def pressure(summary):
    try:
        trend = D(summary["midpoint_change_ticks"])
        if not trend.is_finite():
            return 0
        if trend > 0 and summary["current_book_bias"] == "BUY_HEAVY":
            return 1
        if trend < 0 and summary["current_book_bias"] == "SELL_HEAVY":
            return -1
    except TypeError, ValueError, KeyError, ArithmeticError:
        return 0
    return 0


def checked_quote(q, tick):
    try:
        b, a, bs, az = (D(q[k]) for k in ("bid_price", "ask_price", "bid_size", "ask_size"))
        event, available, observed = (dt(q[k]) for k in ("event_time", "available_time", "as_of"))
        return (
            all(v.is_finite() for v in (b, a, bs, az, tick))
            and tick > 0
            and 0 < b <= a
            and b % tick == 0
            and a % tick == 0
            and min(bs, az) >= 1
            and available <= observed
            and timedelta(0) <= observed - event <= timedelta(seconds=30)
            and bool(q.get("observation_sha256"))
        )
    except KeyError, TypeError, ValueError, ArithmeticError:
        return False


def pick(observations, start, offset, end, tick):
    earliest = start + timedelta(seconds=offset)
    latest = earliest + timedelta(seconds=75)

    def eligible(q):
        event, available, observed = (dt(q[k]) for k in ("event_time", "available_time", "as_of"))
        return earliest <= min(event, available) <= observed <= latest and observed < end

    return min(
        (q for q in observations if eligible(q) and checked_quote(q, tick)),
        default=None,
        key=lambda q: (dt(q["as_of"]), dt(q["event_time"]), q["observation_sha256"]),
    )


def mark(entry, exit_, econ, side, extra):
    assert side in (1, -1) and extra in (0, 1)
    tick, mult = (D(econ[k]) for k in ("tick_size", "multiplier"))
    assert tick > 0 and mult > 0 and checked_quote(entry, tick) and checked_quote(exit_, tick)
    start = D(entry["ask_price" if side == 1 else "bid_price"]) + side * extra * tick
    stop = D(exit_["bid_price" if side == 1 else "ask_price"]) - side * extra * tick
    assert min(start, stop) > 0
    return (
        side * (stop - start) * mult
        - _fee(econ["fees"]["open"], start, mult)
        - _fee(econ["fees"]["close_today"], stop, mult)
    )


def curve(current, start, phase_end, econ, observations, side):
    entry_end = min(phase_end, start + timedelta(seconds=300))
    tick = D(econ["tick_size"])
    later = pick(observations, start, 600, phase_end, tick)
    results = {}
    for delay in DELAYS:
        early = current if delay == "0" else pick(observations, start, int(delay), entry_end, tick)
        results[delay] = (
            None
            if not later or not early
            else dict(covered=mark(early, later, econ, side, 0) > 0, stressed=mark(early, later, econ, side, 1) > 0)
        )
    return results


def summarize(records):
    def summary(group):
        result = {}
        for key in DELAYS:
            ok = [r[key] for r in group if r[key] is not None]
            result[key] = dict(
                n=len(ok), positive=sum(v["covered"] for v in ok), stressed_positive=sum(v["stressed"] for v in ok)
            )
        return result

    complete = [r for r in records if all(r[d] is not None for d in DELAYS)]
    return dict(eligible=len(records), by_delay=summary(records), common=summary(complete))


def malformed(row):
    if row.provider != "completed" or row.status != "DEFERRED":
        return False
    try:
        raw = json.loads(row.raw)
    except TypeError, ValueError:
        return False
    if raw.get("decision") != "CANDIDATE":
        return False
    try:
        _validate_output(raw, set(row.allowed), "strategy")
    except ValueError as e:
        return str(e) == "protection max loss must be a finite positive amount"
    return False


def extract(c, start, end):
    q = text("""
    SELECT r.run_id,r.trigger_payload->>'instrument' AS symbol,s.content AS snap,
       t.content->>'status' AS status,t.content#>>'{input,strategy_data_assessment,status}' AS eligibility,
       t.content#>'{input,snapshot,local_market_summary}' AS summary,
       t.content#>'{input,snapshot,simulation_economics}' AS economics,
       t.content#>>'{provider_receipt,status}' AS provider,
       CASE WHEN t.content->>'status'='DEFERRED' THEN t.content#>>'{provider_receipt,final_texts,0}' END AS raw,
       t.content#>'{input,allowed_refs}' AS allowed, t.content#>>'{output,decision}' AS decision
    FROM agent_checkpoint.v3_autonomy_workflow_run r
    LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT' AND s.recorded_at<:e
    LEFT JOIN agent_shadow.expert_trace t ON t.run_id=r.run_id AND t.task_key='strategy' AND t.recorded_at<:e
    WHERE r.trigger_payload->>'decision_scope'=:scope AND r.created_at>=:b AND r.created_at<:e
      AND r.trigger_payload->>'instrument'=ANY(:symbols)
    ORDER BY r.created_at,r.run_id
    """)
    return c.execute(q, dict(scope=SCOPE, b=start, e=end, symbols=list(CONTRACTS))).mappings().all()


def freeze(records):
    # This step sees each prior request independently and has no access to later books.
    approvals = []
    groups = Counter()
    errors = Counter()

    def record(reason, invalid):
        groups[reason] += 1
        if invalid:
            errors[reason] += 1

    for row in records:
        invalid = malformed(row)
        s = row.snap
        if not row.status:
            record("NO_STRATEGY", invalid)
            continue
        if row.eligibility != "DATA_SUFFICIENT":
            record("DATA_INELIGIBLE", invalid)
            continue
        if not s or not row.summary or not row.economics or not s.get("quote_records"):
            record("NO_INPUT", invalid)
            continue
        assert s["instrument"] == row.symbol and s["decision_scope"] == SCOPE
        view = simulation_model_summary(s, full_snapshot_ref="local:diagnostic")
        assert view["local_market_summary"] == row.summary and view["simulation_economics"] == row.economics
        w = view["window_evidence"]
        if w["window_status"] != "VALID_LATEST_WINDOW" or w["latest_pair_status"] != "QUALIFIED_LATEST":
            record("INVALID_OR_ROLLOVER_WINDOW", invalid)
            continue
        if "statistics" not in w:
            record("SPARSE_WINDOW", invalid)
            continue
        q = s["quote_records"][0]
        cutoff = dt(s["snapshot_at"])
        if (
            s["research_quote_window"]["records"][-1]["observation_sha256"] != q["observation_sha256"]
            or not checked_quote(q, D(row.economics["tick_size"]))
            or not timedelta(0) <= cutoff - dt(q["event_time"]) <= timedelta(seconds=30)
            or dt(q["as_of"]) > cutoff
        ):
            record("CURRENT_BOOK_NOT_VERIFIED", invalid)
            continue
        side = pressure(row.summary)
        if not side:
            record("NO_SAME_DIRECTION", invalid)
            continue
        assert dt(s["phase_start"]) <= cutoff < dt(s["phase_end"])
        record("SAME_DIRECTION", invalid)
        approvals.append(
            (group_id(s), cutoff, q, side, row.economics, invalid, row.decision if row.status == "COMPLETED" else None)
        )
    assert sum(groups.values()) == len(records)
    return approvals, groups, errors


def compare(records):
    tagged, groups, errors = freeze(records)
    observations = defaultdict(dict)
    for item in records:
        s = item.snap
        if not s or not s.get("research_quote_window"):
            continue
        for q in s["research_quote_window"]["records"]:
            if _quote_suffix_facts(s, DataRequirement("quotes", 60, 1, 90), [q]):
                k = q["observation_sha256"]
                books = observations[group_id(s)]
                if k in books:
                    assert q == books[k]
                books[k] = q
    curves = defaultdict(list)
    for identity, start, current, side, econ, invalid, decision in tagged:
        choices = observations[identity].values()
        sample = curve(current, start, dt(identity[-1]), econ, choices, side)
        curves["all"].append(sample)
        if invalid:
            curves["format_failed"].append(sample)
        if decision:
            curves[decision].append(sample)
        curves[identity[0]].append(sample)
    return dict(
        cases=len(records),
        exclusions_and_eligible=dict(groups),
        format_errors=sum(errors.values()),
        format_error_coverage=dict(errors),
        comparison={k: summarize(v) for k, v in curves.items()},
    )


def main(window):
    start, end = (
        (dt("2026-12-09T15:20:00+08:00"), dt(PREVIOUS_END)) if window == "historical" else (dt(FIRST), dt(LAST))
    )
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    with db.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        now = c.scalar(text("SELECT transaction_timestamp()"))
        end = min(now, end)
        assert end > start
        data = extract(c, start, end)
    db.dispose()
    result = compare(data)
    return dict(
        kind="LOCAL_DESCRIPTIVE_ONLY_NO_ORDER_NO_PNL_BACKTEST",
        start=start,
        end_exclusive=end,
        window=window,
        planned_primary_comparison_seconds=180,
        endpoint_seconds=600,
        **result,
    )


if __name__ == "__main__":
    p = ArgumentParser()
    p.add_argument("window", choices=("historical", "next"))
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    out = main(args.window)
    if args.out:
        with args.out.open("x") as f:
            json.dump(out, f, default=str, indent=2)
            f.write("\n")
        print({k: v for k, v in out.items() if k != "comparison"})
        for k in ("all", "format_failed", "CANDIDATE"):
            print(k, out["comparison"].get(k, {}).get("common"))
    else:
        print(json.dumps(out, default=str, indent=2))
