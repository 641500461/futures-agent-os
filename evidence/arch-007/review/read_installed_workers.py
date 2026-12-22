"""Read installed worker/config/log/receipt facts without side effects."""

import hashlib
import json
import plistlib
import subprocess
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.channel_gateway.grok_pull import GrokBinding

ROOT = Path.cwd()
config_path = ROOT / ".runtime/arch007-installed-runtime.json"
config = json.loads(config_path.read_text())
expected = json.loads((ROOT / "evidence/arch-007/2026-10-30/installed-bot-receipts.json").read_text())
binding = GrokBinding(config["account_id"], config["decision_scope"], (config["strategy_ref"],), "futures-agent-os")
workers = {}
for kind in ["learning", "delivery"]:
    label = "sg.fao.arch007." + kind
    plist_path = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    plist = plistlib.loads(plist_path.read_bytes())
    args = plist["ProgramArguments"]
    state = subprocess.run(
        ["launchctl", "print", "gui/" + str(__import__("os").getuid()) + "/" + label],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pid = next(int(line.strip().split(" = ")[1]) for line in state.splitlines() if line.strip().startswith("pid = "))
    actual = subprocess.run(
        ["ps", "-ww", "-p", str(pid), "-o", "args="], capture_output=True, text=True, check=True
    ).stdout
    rows = [
        json.loads(line) for line in Path(plist["StandardOutPath"]).read_text().splitlines() if line.startswith("{")
    ]
    checks = {
        "pid_running": bool(actual.strip()),
        "actual_script_matches_plist": args[1] in actual,
        "keepalive": plist["KeepAlive"] is True,
        "throttle_at_least_30": plist["ThrottleInterval"] >= 30,
        "no_placeholders": all("REPLACE_" not in a for a in args),
        "prod_database": args[args.index("--database-url") + 1]
        == "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
        "at_least_two_rounds": len(rows) >= 2,
    }
    if kind == "learning":
        registry = Path(args[args.index("--binding-registry") + 1])
        checks.update(
            installed_config=Path(args[args.index("--installed-runtime") + 1]) == config_path,
            exact_registry_empty=json.loads(registry.read_text())
            == {"schema_version": "arch007-learning-bindings/1", "entries": []},
            learning_only=all(row["boundary"] == "LEARNING_ONLY_NO_TRADING_AUTHORITY" for row in rows),
            no_failed_work=all(row["work"] is None for row in rows),
        )
    else:
        checks.update(
            correct_bot=args[args.index("--bot-id") + 1] == binding.bot_id,
            correct_conversation=args[args.index("--conversation") + 1] == binding.conversation_id,
            correct_scope=args[args.index("--scope") + 1] == binding.decision_scope,
            exact_version=args[args.index("--installed-config-version") + 1] == config["config_version"],
            first25_then_zero=rows[0]["result"]["recorded"] == 25
            and all(row["result"].get("recorded") == 0 for row in rows[1:]),
            no_inbox_processing=all(row["result"].get("processed") == 0 for row in rows),
        )
    workers[kind] = {
        "pid": pid,
        "label": label,
        "checks": checks,
        "rounds": len(rows),
        "first_two": rows[:2],
        "last_two": rows[-2:],
        "stderr_bytes": Path(plist["StandardErrorPath"]).stat().st_size,
        "plist_sha256": hashlib.sha256(plist_path.read_bytes()).hexdigest(),
    }
engine = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with engine.connect() as c:
    receipt_rows = [
        dict(row)
        for row in c.execute(
            text(
                "SELECT r.*,o.payload_sha256,o.delivery_state,o.delivery_attempts,o.channel,o.conversation_id,o.payload FROM fao.grok_channel_receipt r JOIN fao.outbox o USING(outbox_id) WHERE r.worker_id='grok-fao-installed-007' ORDER BY r.acknowledged_at"
            )
        ).mappings()
    ]
    receipts = []
    for row in receipt_rows:
        old = next(x for x in expected["receipts"] if x["outbox_id"] == str(row["outbox_id"]))
        payload = row["payload"]["payload"]
        source = payload["source"]
        checks = {
            "exact_attempt_worker_hash_ref": all(
                str(row[k]) == str(old[k]) for k in ["attempt_number", "worker_id", "content_sha256", "receipt_ref"]
            ),
            "payloadhash_matches": row["content_sha256"] == row["payload_sha256"],
            "delivered_sent": row["delivery_state"] == "DELIVERED" and row["delivery_level"] == "SENT",
            "correct_bot_binding": payload["bot_id"] == binding.bot_id and payload["binding_key"] == binding.key,
            "correct_conversation": row["conversation_id"] == "futures-agent-os" and row["channel"] == "grok",
            "no_provider_or_human_read": payload["provider_ack_supported"] is False
            and payload["user_read_supported"] is False,
        }
        receipts.append(
            {
                "outbox_id": str(row["outbox_id"]),
                "source_ref": source["source_ref"],
                "source_kind": source["kind"],
                "attempt": row["attempt_number"],
                "receipt_ref": row["receipt_ref"],
                "checks": checks,
            }
        )
    duplicate_keys = c.execute(
        text(
            "SELECT count(*) FROM (SELECT delivery_key FROM fao.outbox WHERE channel='grok' AND conversation_id='futures-agent-os' GROUP BY delivery_key HAVING count(*)>1) x"
        )
    ).scalar_one()
    control = dict(c.execute(text("SELECT paused,stop_token FROM fao.grok_operator_control")).mappings().one())
    producer = dict(
        c.execute(text("SELECT generation,state,producer_id FROM fao.arch_producer_binding")).mappings().one()
    )
    economics = dict(c.execute(text("SELECT cash,realized_pnl,fees FROM fao.grok_simulation_account")).mappings().one())
    preserved = c.execute(
        text(
            "SELECT count(*) FROM fao.arch_legacy_work_transfer t JOIN fao.grok_operator_work w USING(work_id) WHERE disposition='PRESERVED_DELIVERY_PENDING' AND w.status=t.source_snapshot->>'status' AND w.payload=t.source_snapshot->'payload'"
        )
    ).scalar_one()
main = subprocess.run(["ps", "-ww", "-p", "76971", "-o", "args="], capture_output=True, text=True, check=True).stdout
out = {
    "scope": "Read-only installed independent worker and exact receipt verification",
    "workers": workers,
    "receipts": receipts,
    "receipt_count": len(receipts),
    "duplicate_delivery_keys": duplicate_keys,
    "main_service_pid76971_still_running": "run_grok_simulation_service.py" in main,
    "control": control,
    "producer": producer,
    "economics": economics,
    "preserved_pending_work": preserved,
    "highest_confirmed_delivery": "SENT_BOT_READ_CONFIRMATION_ONLY; no provider ACK/user read inferred",
    "ui_confirmation": "root actual AX artifact still pending at this review; SQL receipts verified here",
}
Path("evidence/arch-007/review/installed-workers-and-receipts-readonly.json").write_text(
    json.dumps(out, indent=2, default=str) + "\n"
)
assert all(all(w["checks"].values()) for w in workers.values()), workers
assert len(receipts) == 10 and all(all(r["checks"].values()) for r in receipts), receipts
assert (
    duplicate_keys == 0
    and control["paused"]
    and producer == {"generation": 4, "state": "SHADOW", "producer_id": "internal-main"}
    and preserved == 10
    and out["main_service_pid76971_still_running"]
)
print(
    json.dumps(
        {
            "workers": {
                k: {"pid": v["pid"], "rounds": v["rounds"], "all_checks": all(v["checks"].values())}
                for k, v in workers.items()
            },
            "receipts": len(receipts),
            "duplicate_delivery_keys": duplicate_keys,
            "main_alive": out["main_service_pid76971_still_running"],
            "producer": producer,
            "control": control,
            "preserved": preserved,
        }
    )
)
