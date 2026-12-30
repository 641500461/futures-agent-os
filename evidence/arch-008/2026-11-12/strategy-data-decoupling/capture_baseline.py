"""Read-only LH/I configuration/authority baseline; no credentials or stop token."""

from pathlib import Path
import json
import hashlib
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[4]


def main():
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    d = {
        "config": {
            k: cfg[k]
            for k in (
                "schema_version",
                "account_id",
                "decision_scope",
                "strategy_ref",
                "instrument",
                "instruments",
                "config_version",
                "binding_id",
                "binding_version",
                "mandate_id",
                "mandate_version",
                "qualified_run_versions",
                "real_routing_enabled",
            )
        },
        "config_sha256": hashlib.sha256((ROOT / ".runtime/maint004/installed.json").read_bytes()).hexdigest(),
        "registries": {},
    }
    for key in ("expert_registry", "full_phase_registry", "execution_policy"):
        p = Path(cfg[key])
        value = json.loads(p.read_text())
        d["registries"][key] = {
            "path": str(p.relative_to(ROOT)),
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "profiles": {
                role: {
                    "config": entry["config"],
                    "status": entry["qualification"]["status"],
                    "profile_sha256": entry["qualification"]["profile_sha256"],
                }
                for role, entry in value.get("profiles", {}).items()
            },
            "activation": value.get("activation"),
        }
    with create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp").connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        d["snapshot"] = dict(
            c.execute(
                text(
                    "SELECT now() cutoff,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
                )
            )
            .mappings()
            .one()
        )
        d["producer_strategies"] = [
            dict(r)
            for r in c.execute(
                text("SELECT account_id,decision_scope,strategy_ref FROM fao.arch_producer_strategy")
            ).mappings()
        ]
        d["mode"] = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT version,run_versions_sha256,expires_at,scope_snapshot FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1"
                ),
                dict(id=cfg["binding_id"]),
            ).mappings()
        ]
        d["account_protection"] = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT (SELECT count(*) FROM fao.grok_simulation_lot) lots,(SELECT count(*) FROM fao.grok_simulation_order WHERE status NOT IN ('FILLED','CANCELLED','REJECTED','EXPIRED')) working_orders,(SELECT count(*) FROM fao.grok_simulation_fill) fills,paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton"
                )
            ).mappings()
        ]
        d["fingerprints"] = {
            table: dict(
                c.execute(
                    text(
                        f"SELECT count(*) n,md5(COALESCE(string_agg(row_to_json(t)::text, E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM {table} t"
                    )
                )
                .mappings()
                .one()
            )
            for table in (
                "fao.grok_simulation_account",
                "fao.grok_simulation_order",
                "fao.grok_simulation_fill",
                "fao.grok_simulation_lot",
                "fao.grok_simulation_ledger",
            )
        }
    path = Path(__file__).with_name("baseline.json")
    if path.exists():
        raise RuntimeError("baseline already exists; preserve original snapshot")
    path.write_text(json.dumps(d, ensure_ascii=False, indent=2, default=str) + "\n")
    print(
        json.dumps(
            {
                "snapshot": d["snapshot"],
                "strategies": d["producer_strategies"],
                "protection": d["account_protection"],
                "roles": {
                    key: {role: entry["config"]["revision"] for role, entry in value["profiles"].items()}
                    for key, value in d["registries"].items()
                },
            },
            ensure_ascii=False,
            default=str,
        )
    )


if __name__ == "__main__":
    main()
