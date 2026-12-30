"""Original-column COPY TO STDOUT only, compared against precutover backup."""

import re
import json
import hashlib
from collections import Counter
from pathlib import Path
import psycopg

p = Path(".runtime/arch007-backup/pre-cutover-business-facts.sql")
data = p.read_text()
out = {"task": "ARCH-007", "source_backup": str(p), "production_writes": False, "checks": {}}
with psycopg.connect(
    "dbname=fao_grok_simulation user=qiu host=/tmp", options="-c default_transaction_read_only=on"
) as c:
    with c.cursor() as cur:
        cur.execute("show transaction_read_only")
        out["readonly"] = cur.fetchone()[0]
        cur.execute("select clock_timestamp()")
        out["observed_at"] = str(cur.fetchone()[0])
        for table, columns, raw in re.findall(r"COPY fao\.(\w+) \(([^)]+)\) FROM stdin;\n(.*?)\n\\\.", data, re.S):
            if table not in [
                "grok_learning_trade_review",
                "grok_operator_daily_report",
                "grok_operator_weekly_report",
                "grok_simulation_account",
                "grok_simulation_order",
                "grok_simulation_fill",
                "grok_simulation_ledger",
            ]:
                continue
            assert re.fullmatch(r"[a-z0-9_, ]+", columns)
            chunks = []
            with cur.copy(f"COPY (SELECT {columns} FROM fao.{table}) TO STDOUT") as copy:
                for block in copy:
                    chunks.append(bytes(block))
            current = b"".join(chunks).decode()
            before = Counter(raw.splitlines())
            after = Counter(current.splitlines())
            missing = before - after
            out["checks"][table] = {
                "baseline_rows": sum(before.values()),
                "current_rows": sum(after.values()),
                "all_original_rows_exact": not missing,
                "missing_original_rows": sum(missing.values()),
                "baseline_sorted_sha256": hashlib.sha256("\n".join(sorted(before.elements())).encode()).hexdigest(),
                "current_sorted_sha256": hashlib.sha256("\n".join(sorted(after.elements())).encode()).hexdigest(),
            }
            if table == "grok_simulation_account":
                out["checks"][table]["observed_column_deltas"] = {
                    k: {"original": a, "current": b}
                    for k, a, b in zip(columns.split(", "), raw.split("\t"), current.strip("\n").split("\t"))
                    if a != b
                }
account = out["checks"]["grok_simulation_account"]
if not account["all_original_rows_exact"]:
    delta = account["observed_column_deltas"]
    with psycopg.connect(
        "dbname=fao_grok_simulation user=qiu host=/tmp", options="-c default_transaction_read_only=on"
    ) as c:
        with c.cursor() as cur:
            cur.execute(
                "select trading_date from fao.grok_simulation_market_mark where instrument='SHFE.AG2612' order by consume_seq desc limit 1"
            )
            trading_date = str(cur.fetchone()[0])
    account["accepted_canonical_daily_roll"] = (
        set(delta) == {"daily_trading_date"}
        and delta["daily_trading_date"]["current"] == trading_date
        and delta["daily_trading_date"]["original"] < trading_date
    )
    account["original_column_delta"] = delta
    account["latest_exact_instrument_trading_date"] = trading_date
out["all_pass"] = out["readonly"] == "on" and all(
    v["all_original_rows_exact"] or v.get("accepted_canonical_daily_roll", False) for v in out["checks"].values()
)
Path("evidence/arch-007/2026-11-03/independent-original-reports-economics-copy-readonly.json").write_text(
    json.dumps(out, indent=2) + "\n"
)
print(json.dumps(out, indent=2))
assert out["all_pass"]
