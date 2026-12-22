"""Input/reach audit on original local snapshots. No fill inference or strategy selection."""

from collections import Counter
from datetime import datetime
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration import bar_review as qr
from stream import COSTS, HERE, OUT, write_once, PLAN
from historical import LOCAL
from audit import check


START = "2026-12-16T00:26:21+08:00"
END = "2026-12-22T11:07:00+08:00"
COHORT = """SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'scheduled_for' AS slot,
r.trigger_payload->>'instrument' AS symbol,r.trigger_payload->>'account_id' AS account_ref,
CASE WHEN t.content->>'status'='COMPLETED' THEN t.content#>>'{output,decision}' ELSE 'OTHER' END AS old_decision
FROM agent_checkpoint.v3_autonomy_workflow_run r
LEFT JOIN agent_shadow.expert_trace t ON r.run_id=t.run_id AND t.task_key='strategy' AND t.recorded_at<:end
WHERE r.created_at>=:start AND r.created_at<:end AND r.trigger_payload->>'decision_scope'=:scope
ORDER BY r.created_at,r.run_id"""
READ = """SELECT run_id,content AS snap FROM agent_shadow.artifact
WHERE run_id=ANY(:ids) AND kind='SNAPSHOT' AND recorded_at<:end"""


def snapshots(account_id):
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    try:
        with db.begin() as c:
            c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            if c.scalar(text("SHOW transaction_read_only")) != "on":
                raise ValueError("READ_ONLY_REQUIRED")
            events = list(c.execute(text(COHORT), dict(start=START, end=END, scope=qr.SCOPE)).mappings())
            if len(events) != len({e.run_id for e in events}):
                raise ValueError("MULTIPLE_STRATEGY_TRACES")
            for offset in range(0, len(events), 40):
                batch = events[offset : offset + 40]
                data = {}
                for item in c.execute(text(READ), dict(ids=[e.run_id for e in batch], end=END)).mappings():
                    if item.run_id in data:
                        raise ValueError("DUPLICATE_SOURCE")
                    data[item.run_id] = item.snap
                for event in batch:
                    s = data.get(event.run_id)
                    if (
                        event.symbol not in COSTS
                        or account_id != event.account_ref
                        or s is not None
                        and (
                            s["instrument"] != event.symbol
                            or s["decision_scope"] != qr.SCOPE
                            or s["account_id"] != account_id
                            or datetime.fromisoformat(s["snapshot_at"]) >= datetime.fromisoformat(END)
                        )
                    ):
                        raise ValueError("SOURCE_SCOPE_MISMATCH")
                    yield event, s
    finally:
        db.dispose()


PRIOR = HERE.parent / "fill-diagnosis" / "outcome.json"
OLD = ("DEFER", "NO_TRADE", "CANDIDATE", "OTHER")


def verify_totals(data, prior):
    check(prior["start"] == data["start"] == START and prior["end_exclusive"] == data["end"] == END, "COHORT_CUT")
    check(data["inputs"] == prior["total"]["workflows"] == 1268, "ORIGINAL_COHORT")
    check(set(data["instruments"]) == set(COSTS) == set(prior["by_contract"]), "CONTRACTS")
    for symbol, values in data["instruments"].items():
        old = prior["by_contract"][symbol]
        stops = Counter(old["first_stop"])
        d = Counter(values["old"])
        check(sum(d.values()) == old["workflows"] == values["rounds"], "ORIGINAL_TOTAL")
        check(
            d["DEFER"] == stops["STRATEGY_DEFER"]
            and d["NO_TRADE"] == stops["STRATEGY_NO_TRADE"]
            and d["CANDIDATE"] == stops["CRITIC_DEFER"]
            and set(d) <= set(OLD),
            "ORIGINAL_DECISIONS",
        )
    check(data["inputs"] == sum(i["rounds"] for i in data["instruments"].values()), "COVERAGE")


def summarize(items):
    output = {}
    for i in COSTS:
        group = [v for v in items if v["name"] == i]
        output[i] = dict(
            rounds=len(group),
            old=Counter(v["old"] for v in group),
            early=sum(v["early"] for v in group),
            post=sum(v["day"] > PLAN["sample"][1] for v in group),
            minute=sum(v["minutes"] >= 30 for v in group),
            daily=sum(v["days"] >= 12 for v in group),
            both=sum(v["minutes"] >= 30 and v["days"] >= 12 for v in group),
            most_minutes=max(v["minutes"] for v in group),
            most_daily=max(v["days"] for v in group),
        )
    return dict(
        start=START,
        end=END,
        inputs=len(items),
        instruments=output,
        execution_authority=False,
        provider_calls=0,
        order_calls=0,
    )


def capture():
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    check(cfg["real_routing_enabled"] is False, "SIMULATION_ONLY")
    items = []
    for event, s in snapshots(cfg["account_id"]):
        check(s and event.old_decision in OLD, "EXPECTED_INPUT_OR_TRACE_MISSING")
        cutoff = datetime.fromisoformat(s["snapshot_at"]).astimezone(LOCAL)
        series = s.get("research_bar_series") or {}
        items.append(
            dict(
                name=event.symbol,
                old=event.old_decision,
                day=s["trading_date"],
                boundary=cutoff.replace(second=0, microsecond=0).isoformat(),
                early=cutoff.second < qr.OBSERVATION_SECONDS,
                minutes=len(series.get("60", {}).get("research_bars", [])),
                days=len(series.get("86400", {}).get("research_bars", [])),
            )
        )
    result = summarize(items)
    verify_totals(result, json.loads(PRIOR.read_text()))
    write_once(OUT / "original-observations.json", items)
    write_once(HERE / "retained.json", result)
    print(
        result["inputs"],
        "inputs",
        sum(i["both"] for i in result["instruments"].values()),
        "with both lengths",
        sum(i["post"] for i in result["instruments"].values()),
        "later",
    )


if __name__ == "__main__":
    capture()
