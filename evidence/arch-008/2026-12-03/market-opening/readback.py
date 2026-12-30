"""Read the first two regular Dec 3 slots for the reviewed simulation binding."""

from datetime import datetime, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


LOCAL = ZoneInfo("Asia/Shanghai")
OPEN = datetime(2026, 12, 3, 9, tzinfo=LOCAL)
ROOT = Path.cwd()
MANIFEST = ROOT / ".runtime/main-live-audit-20261202/release-source/manifest.ready.json"
QUERY = text("""
SELECT r.run_id::text, r.created_at, r.updated_at, r.run_status,
       (r.trigger_payload->>'scheduled_for')::timestamptz AS slot,
       r.trigger_payload->>'instrument' AS instrument,
       s.content_sha256 AS snapshot_sha256, s.content AS snapshot,
       a.content_sha256 AS scan_sha256, a.content AS scan,
       i.outcome, i.order_id IS NOT NULL AS has_order,
       COALESCE(roles.receipts, '[]'::jsonb) AS receipts
FROM agent_checkpoint.v3_autonomy_workflow_run r
JOIN agent_shadow.expert_trace p ON p.run_id=r.run_id AND p.task_key='arch007:producer-claim'
JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT'
JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN'
LEFT JOIN fao.arch_trade_intent i ON i.request_key='arch007:'||r.run_id::text
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object(
        'role', t.task_key, 'recorded_at', t.recorded_at, 'status', t.content->>'status',
        'decision', t.content->'output'->>'decision', 'failure', t.content->>'failure_code',
        'model', t.content->'provider_receipt'->>'model',
        'reasoning_effort', t.content->'provider_receipt'->>'reasoning_effort'
    ) ORDER BY t.recorded_at,t.task_key) AS receipts
    FROM agent_shadow.expert_trace t WHERE t.run_id=r.run_id
    AND t.task_key IN ('main_select','strategy','main_synthesize','pre_trade_critic','portfolio','risk_analyst')
) roles ON true
WHERE r.trigger_origin='SCHEDULE' AND r.trigger_idempotency_key LIKE 'arch002:%'
  AND r.trigger_payload->>'account_id' IN (:account,:typed_account)
  AND r.trigger_payload->>'decision_scope'=:scope
  AND r.trigger_payload->>'instrument' IN ('DCE.LH2701','DCE.I2701')
  AND (r.trigger_payload->>'scheduled_for')::timestamptz IN (:opening,:regular)
  AND p.content->'producer_claim'->>'account_id'=:account
  AND p.content->'producer_claim'->>'decision_scope'=:scope
  AND p.content->'producer_claim'->>'producer_id'='internal-main'
  AND p.content->'producer_claim'->>'generation'='25'
  AND p.content->'producer_claim'->>'config_version'=:config
ORDER BY slot,instrument,r.run_id
""")


def local_time(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    return stamp.astimezone(LOCAL)


def quote(record):
    data = {key: record[key] for key in ("bid_price", "ask_price", "bid_size", "ask_size")}
    return dict(data, as_of=local_time(record["as_of"]).isoformat())


def compact(row):
    snapshot, scan = row["snapshot"], row["scan"]
    window = snapshot["research_quote_window"]
    assessment = scan["strategy_data_assessment"]
    snapshot_time = local_time(snapshot["snapshot_at"])
    quotes = [quote(record) for record in window["records"]]
    sampled = {item["as_of"][:16] for item in quotes}
    minutes = [OPEN + timedelta(minutes=n) for n in range(11)]
    missing = [
        stamp.strftime("%H:%M")
        for stamp in minutes
        if stamp + timedelta(minutes=1) <= snapshot_time and stamp.isoformat()[:16] not in sampled
    ]
    return {
        "run_id": row["run_id"],
        "instrument": row["instrument"],
        "workflow_status": row["run_status"],
        "slot": local_time(row["slot"]).isoformat(),
        "enqueued_at": local_time(row["created_at"]).isoformat(),
        "finished_at": local_time(row["updated_at"]).isoformat(),
        "snapshot_at": snapshot_time.isoformat(),
        "snapshot_sha256": row["snapshot_sha256"],
        "scan_sha256": row["scan_sha256"],
        "data_status": assessment["status"],
        "data_gaps": assessment["gaps"],
        "window_status": window["status"],
        "sampled_quotes": quotes,
        "missing_complete_minutes": missing,
        "current_quotes": [quote(record) for record in snapshot["quote_records"]],
        "graph_duration_ms": scan.get("stage_timing", {}).get("elapsed_millis"),
        "decision": scan["decision"],
        "receipts": row["receipts"],
        "candidate": scan.get("candidate_ready", False),
        "owner_outcome": row["outcome"],
        "has_simulated_order": row["has_order"],
    }


def main():
    manifest = json.loads(MANIFEST.read_text())
    config = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert manifest["generation"] == 25 and config["binding_version"] == 13
    assert config["decision_scope"] == manifest["scope"] == "main-lh-i-simulation"
    assert not config["real_routing_enabled"]
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=7000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            rows = [
                compact(row)
                for row in connection.execute(
                    QUERY,
                    {
                        "account": manifest["account_id"],
                        "typed_account": config["account_id"],
                        "scope": manifest["scope"],
                        "config": config["config_version"],
                        "opening": OPEN,
                        "regular": OPEN + timedelta(minutes=10),
                    },
                ).mappings()
            ]
    finally:
        engine.dispose()
    print(
        json.dumps(
            {
                "observed_at": datetime.now(LOCAL).isoformat(),
                "generation": 25,
                "mode": 13,
                "read_only": True,
                "rows": rows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
