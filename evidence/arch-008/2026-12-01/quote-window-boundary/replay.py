"""Read-only comparison of legacy and explicit opt-in quote window assessments."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path

from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.strategy_data_requirements import (
    FRESH_PREVIOUS_PAIR_ON_ROLLOVER,
    StrategyDataRegistry,
    _quote_facts,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("--historical", type=Path)
    args = parser.parse_args()
    raw = args.frozen.read_bytes()
    data = json.loads(raw)
    legacy = StrategyDataRegistry.from_policy(data["execution_policy"])
    opted = StrategyDataRegistry.from_policy(
        {
            **data["execution_policy"],
            "quote_window_boundary_mode": FRESH_PREVIOUS_PAIR_ON_ROLLOVER,
        }
    )
    counts = Counter()
    changes = []

    def check(run_id, snapshot, *, archived=None):
        contract = next(c for c in legacy.contracts if c.instrument == snapshot["instrument"])
        old = legacy.assess(contract.binding, snapshot)
        new = opted.assess(contract.binding, snapshot)
        if archived is not None:
            assert old == archived
        counts[old["status"] + " -> " + new["status"]] += 1
        if old["status"] != new["status"]:
            facts = _quote_facts(snapshot, contract.requirements[0], boundary_mode=FRESH_PREVIOUS_PAIR_ON_ROLLOVER)
            changes.append(
                {
                    "run_id": run_id,
                    "old_status": old["status"],
                    "new_status": new["status"],
                    "sample_times": facts["sample_times"],
                    "latest_at": facts["latest_at"],
                    "latest_age_seconds": (
                        datetime.fromisoformat(snapshot["snapshot_at"]) - datetime.fromisoformat(facts["latest_at"])
                    ).total_seconds(),
                }
            )

    for row in data["runs"]:
        if row["snapshot"] is None:
            continue
        assert digest(row["snapshot"]) == row["snapshot_sha256"]
        result = row["result"]
        archived = result.get("strategy_data_assessment") or next(
            iter(result.get("strategy_data_assessments", [])), None
        )
        check(row["run_id"], row["snapshot"], archived=archived)
    assert len(changes) == 2
    assert args.frozen.read_bytes() == raw
    report = {
        "frozen_sha256": hashlib.sha256(raw).hexdigest(),
        "legacy_assessments_match_archived": True,
        "counts": dict(counts),
        "changed": list(changes),
        "input_unchanged": True,
        "scope": "QUOTE_GATE_ONLY_NO_PROVIDER_CALLS_OR_ORDER_AUTHORITY",
    }
    if args.historical:
        history_raw = args.historical.read_bytes()
        history = json.loads(history_raw)
        counts.clear()
        changes.clear()
        excluded = 0
        for row in history["runs"]:
            if (row["snapshot_source"], row["quality"], row["expired"]) != (
                "qualified_ram_q4_bid_ask_quotes",
                "Q4_EXECUTION",
                "false",
            ):
                excluded += 1
                continue
            # This archive is a compact projection, not a full original snapshot.
            snapshot = {key: row[key] for key in ("snapshot_at", "phase_start", "phase_end", "trading_date", "session")}
            snapshot.update(
                source=row["snapshot_source"],
                instrument="DCE.LH2701",
                decision_scope="main-lh-i-simulation",
                research_quote_window=row["quote_window"] or {},
            )
            check(row["run_id"], snapshot)
        assert args.historical.read_bytes() == history_raw
        report["historical_quote_projection"] = {
            "input_sha256": hashlib.sha256(history_raw).hexdigest(),
            "total_runs": len(history["runs"]),
            "excluded_unqualified": excluded,
            "counts": dict(counts),
            "changed": list(changes),
            "limitation": "Compact quote projection only; no full-result or model replay claimed",
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
