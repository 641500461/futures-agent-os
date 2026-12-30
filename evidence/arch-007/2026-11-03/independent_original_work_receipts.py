"""Exact original work IDs/fields and original channel receipt preservation, readonly."""

import json
import hashlib
from pathlib import Path
from datetime import datetime
from sqlalchemy import create_engine, text

B = Path("evidence/arch-007/2026-11-03")
base = Path("evidence/arch-007/2026-10-30")
index = json.loads((base / "legacy-work-and-outage-inventory.json").read_text())
mp = Path(index["pending_research_full_manifest"]["local_backup"])
manifest = json.loads(mp.read_text())
receipts = json.loads((base / "installed-bot-receipts.json").read_text())["receipts"]
checks = {
    "original_manifest_hash_exact": hashlib.sha256(mp.read_bytes()).hexdigest()
    == index["pending_research_full_manifest"]["content_sha256"]
}
o = {"task": "ARCH-007", "production_writes": False, "checks": checks}
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    o["observed_at"] = str(c.execute(text("select clock_timestamp()")).scalar_one())
    work = [
        dict(r)
        for r in c.execute(
            text(
                "select w.*,t.disposition from fao.grok_operator_work w join fao.arch_legacy_work_transfer t using(work_id)"
            )
        ).mappings()
    ]
    by = {str(r["work_id"]): r for r in work}
    bad = []
    old_nonresearch = []
    research = []
    for r in manifest["active_work"]:
        actual = by.get(r["work_id"])
        if actual is None:
            bad.append([r["work_id"], "missing"])
            continue
        if r["kind"] == "RESEARCH_CONTEXT":
            research.append(r["work_id"])
            if (
                actual["status"] != "EXPIRED"
                or actual["disposition"] != "RESEARCH_REVOKED"
                or actual["lease_until"] is not None
            ):
                bad.append([r["work_id"], "research_not_revoked"])
        else:
            old_nonresearch.append(r["work_id"])
            for k, v in r.items():
                a = actual[k]
                if isinstance(a, datetime) and v is not None:
                    v = datetime.fromisoformat(v)
                elif k == "work_id":
                    a, v = str(a), str(v)
                if a != v:
                    bad.append([r["work_id"], k])
    checks["original1499_IDs_retained"] = len(manifest["active_work"]) == 1499 and all(
        r["work_id"] in by for r in manifest["active_work"]
    )
    checks["original1489_research_revoked_and_original10_pending_exact"] = (
        len(research) == 1489 and len(old_nonresearch) == 10 and not bad
    )
    o["work_mismatches"] = bad
    got = [
        dict(r)
        for r in c.execute(
            text(
                "select r.*,o.payload_sha256,o.delivery_state,o.channel,o.conversation_id from fao.grok_channel_receipt r join fao.outbox o using(outbox_id) where o.conversation_id='futures-agent-os'"
            )
        ).mappings()
    ]
    rb = {str(r["outbox_id"]): r for r in got}
    bad = []
    for old in receipts:
        r = rb.get(old["outbox_id"])
        if r is None:
            bad.append([old["outbox_id"], "missing"])
            continue
        for k in [
            "attempt_number",
            "worker_id",
            "content_sha256",
            "receipt_ref",
            "delivery_level",
            "acknowledged_at",
            "conversation_id",
            "channel",
        ]:
            a, v = r[k], old[k]
            if isinstance(a, datetime):
                v = datetime.fromisoformat(v)
            if a != v:
                bad.append([old["outbox_id"], k])
    checks["original10_receipts_exact"] = len(receipts) == 10 and not bad
    checks["all134receipt_payloads_exact_SENT"] = len(got) == 134 and all(
        r["content_sha256"] == r["payload_sha256"]
        and r["delivery_level"] == "SENT"
        and r["delivery_state"] == "DELIVERED"
        for r in got
    )
    o["receipt_mismatches"] = bad
    o["receipt_count"] = len(got)
    o["all_pass"] = all(checks.values())
    o["delivery_semantics"] = (
        "SENT only. Newer pending notifications persist; no all-delivered, providerACK or USERREAD assertion."
    )
(B / "independent-original-work-receipts.json").write_text(json.dumps(o, indent=2, default=str) + "\n")
print(json.dumps(o, indent=2, default=str))
assert o["all_pass"]
