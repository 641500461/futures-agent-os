"""Capture independent immutable review baseline with SQL SELECT only."""

import json
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest

B = Path("evidence/arch-007/review")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
o = {
    "config": cfg,
    "registries": {k: json.loads(Path(cfg[k]).read_text()) for k in ["expert_registry", "full_phase_registry"]},
}
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    o["captured_at"] = str(c.execute(text("select clock_timestamp()")).scalar_one())
    o["read_only"] = c.execute(text("show transaction_read_only")).scalar_one()
    for key, q in {
        "channel_receipt_rows": "select to_jsonb(r) as row from fao.grok_channel_receipt r",
        "legacy_transfer_rows": "select to_jsonb(r) as row from fao.arch_legacy_work_transfer r",
        "account_rows": "select to_jsonb(r) as row from fao.grok_simulation_account r",
        "order_rows": "select to_jsonb(r) as row from fao.grok_simulation_order r",
        "fill_rows": "select to_jsonb(r) as row from fao.grok_simulation_fill r",
        "ledger_rows": "select to_jsonb(r) as row from fao.grok_simulation_ledger r",
    }.items():
        rows = list(c.execute(text(q)).scalars())
        o[key] = {"count": len(rows), "row_digests": sorted(digest(r) for r in rows)}
    o["receipt_ids"] = [dict(r) for r in c.execute(text("select * from fao.grok_channel_receipt")).mappings()]
    o["pending_old_research_leases"] = [
        dict(r)
        for r in c.execute(
            text(
                "select work_id,kind,status,lease_until from fao.grok_operator_work where kind='RESEARCH_CONTEXT' and status in ('PENDING','CLAIMED')"
            )
        ).mappings()
    ]
    o["workflow_nonterminal"] = [
        dict(r)
        for r in c.execute(
            text(
                "select run_id,run_status,lease_owner,lease_expires_at,created_at from agent_checkpoint.v3_autonomy_workflow_run where run_status not in ('COMPLETED','DEFERRED','FAILED','CANCELLED')"
            )
        ).mappings()
    ]
(B / "2026-11-02-refresh-independent-baseline.json").write_text(json.dumps(o, indent=2, default=str) + "\n")
print({k: v["count"] for k, v in o.items() if isinstance(v, dict) and "count" in v})
print("oldleases", o["pending_old_research_leases"], "workflow_nonterminal", o["workflow_nonterminal"])
