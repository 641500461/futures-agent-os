"""Immediate state all from one SQL statement/database clock, readonly."""

import json
import sys
from pathlib import Path
from sqlalchemy import create_engine, text

B = Path("evidence/arch-007/2026-11-03")
stage = int(sys.argv[1])
unpaused = len(sys.argv) > 2 and sys.argv[2] == "resumed"
static = json.loads((B / f"independent-current-{stage}.json").read_text())
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    row = dict(
        c.execute(
            text(
                """with n as (select clock_timestamp() as now),q as (select m.instrument,m.as_of,e.status,m.snapshot_id from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument='SHFE.AG2612' and e.status='CONSUMED' order by m.consume_seq desc limit 1) select n.now,to_jsonb(s) service,to_jsonb(p) producer,to_jsonb(o) control,to_jsonb(q) quote,(select payload from fao.grok_operator_context_by_instrument where instrument='SHFE.AG2612') context,extract(epoch from n.now-s.heartbeat_at) heartbeat_age,extract(epoch from n.now-q.as_of) quote_age,(select count(*) from fao.grok_simulation_outage where ended_at is null) open_outages from n,fao.grok_simulation_service s,fao.arch_producer_binding p,fao.grok_operator_control o,q"""
            )
        )
        .mappings()
        .one()
    )
    checks = {
        "static_new_deployment_ready": static["static_ready"],
        "current_service_RUNNING_fresh": row["service"]["status"] == "RUNNING" and 0 <= row["heartbeat_age"] <= 10,
        "exact_current_Q4": row["quote"]["instrument"] == "SHFE.AG2612"
        and row["context"]["quality"] == "Q4_EXECUTION"
        and row["context"]["snapshot_id"].endswith(str(row["quote"]["snapshot_id"]))
        and 0 <= row["quote_age"] <= 30,
        "no_open_outage": row["open_outages"] == 0,
        "exact_producer_generation_state": row["producer"]["generation"] == stage
        and row["producer"]["state"] == ("ACTIVE" if stage == 11 else "PAUSED_NEW_OPEN")
        and row["producer"]["config_version"] == static["producer"]["config_version"],
        "current_stopclear_and_control": row["control"]["stop_token"] is None
        and row["control"]["paused"] == (not unpaused),
    }
    row.update(
        task="ARCH-007",
        checks=checks,
        production_writes=False,
        verdict=(
            "ACCEPT_CURRENT_RESUMED_FIELD"
            if unpaused
            else "READY_FOR_CANONICAL_ROOT_RESUME"
            if stage == 11
            else "READY_FOR_ROOT_G11_ACTIVE_WHILE_ACCOUNT_PAUSED"
        )
        if all(checks.values())
        else "NOT_READY",
        linked_static_review=f"independent-current-{stage}.json",
        reviewer=static["reviewer"],
        limitation="Short-lived readonly observation; canonical owner must recheck current gates. No permit fabricated or authority renewed.",
    )
    (B / f"independent-immediate-{stage}{'-resumed' if unpaused else ''}.json").write_text(
        json.dumps(row, indent=2, default=str) + "\n"
    )
    print(json.dumps(row, indent=2, default=str))
