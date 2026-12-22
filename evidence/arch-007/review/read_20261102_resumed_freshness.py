"""Immediate SELECT-only short-lived resume facts, linked to full unchanged review."""

import json
from pathlib import Path
from sqlalchemy import create_engine, text

B = Path("evidence/arch-007/review")
prior = json.loads((B / "2026-11-02-final-resumed-field-readonly.json").read_text())
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:

    def one(q):
        return dict(c.execute(text(q)).mappings().one())

    service = one("select * from fao.grok_simulation_service")
    producer = one("select * from fao.arch_producer_binding")
    control = one("select paused,stop_token from fao.grok_operator_control")
    quote = one(
        "select m.instrument,m.as_of,e.status from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument='SHFE.AG2612' and e.status='CONSUMED' order by m.consume_seq desc limit 1"
    )
    outages = [
        dict(r) for r in c.execute(text("select * from fao.grok_simulation_outage where ended_at is null")).mappings()
    ]
    now = c.execute(text("select clock_timestamp()")).scalar_one()
    checks = {
        "full_static_review_other_checks_passed": all(
            v for k, v in prior["checks"].items() if k not in ["service_RUNNING_fresh", "no_open_outage"]
        ),
        "service_RUNNING_fresh": service["status"] == "RUNNING"
        and 0 <= (now - service["heartbeat_at"]).total_seconds() <= 10,
        "exact_quote_fresh": quote["instrument"] == "SHFE.AG2612" and 0 <= (now - quote["as_of"]).total_seconds() <= 30,
        "no_open_outage": not outages,
        "g9ACTIVE": producer["generation"] == 9
        and producer["state"] == "ACTIVE"
        and producer["config_version"] == prior["producer"]["config_version"],
        "account_unpaused_nostop": not control["paused"] and control["stop_token"] is None,
    }
    o = {
        "task": "ARCH-007",
        "observed_at": str(now),
        "linked_full_review": "2026-11-02-final-resumed-field-readonly.json",
        "service": service,
        "producer": producer,
        "control": control,
        "quote": quote,
        "open_outages": outages,
        "checks": checks,
        "verdict": "ACCEPT_CURRENT_RESUMED_SIMULATION_FIELD" if all(checks.values()) else "NOT_READY",
        "limitation": "Short-lived read-only observation. Canonical guarded resume completed; current facts remain enforced for each owner admission, no health permit manufactured. G8 natural trace proves same new deployed source/config but is explicitly not a g9 producer pin.",
        "production_writes": False,
        "task_complete": False,
        "reviewer": prior["reviewer"],
    }
(B / "2026-11-02-final-resumed-freshness-readonly.json").write_text(json.dumps(o, indent=2, default=str) + "\n")
print(json.dumps(o, indent=2, default=str))
