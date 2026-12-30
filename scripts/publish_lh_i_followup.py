#!/usr/bin/env python3
"""Prepare, or explicitly publish, LH/I research freeze then coverage assessment.

Default is read-only preview. --apply targets only the existing local pilot DB.
No model, quote collection, strategy activation or trading entrypoint is invoked.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.adapters.live_pilot_simulation import LivePilotSimulation
from futures_agent_os.learning_review.arch_learning import digest
from futures_agent_os.learning_review.live_trade_reviews import _read_experimental_reviews
from futures_agent_os.research_experiment.lh_i_followup import (
    CONTRACT,
    FREEZE_MODE,
    RESULT_MODE,
    SCOPE,
    INSTRUMENTS,
    freeze_followup,
    assess_coverage,
)

ROOT = Path(__file__).resolve().parents[1]
DATABASE = "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish(connection, *, event_id, instrument, at, payload):
    connection.execute(
        text("""INSERT INTO fao.maint003_event_evidence
        (event_id,actual_contract,event_at,payload) VALUES(:id,:instrument,:at,CAST(:payload AS JSONB))"""),
        {"id": event_id, "instrument": instrument, "at": at, "payload": json.dumps(payload)},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-report", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    report = args.source_report.resolve()
    if not report.is_relative_to(ROOT / "evidence/arch-008/2026-11-12/lh-i-learning"):
        raise ValueError("source report must belong to the authorized LH/I evidence directory")
    source_report = json.loads(report.read_text())
    report_sha = file_sha(report)
    original_reviews = [item["review"] for item in source_report["rounds"]]
    original_refs = {item["review_ref"] for item in original_reviews}
    if len(original_reviews) != 6 or len(original_refs) != 6 or source_report["decision_scope"] != SCOPE:
        raise ValueError("immutable development report must contain all six original reviews")
    engine = create_engine(DATABASE)
    account = str(LivePilotSimulation().account_id)
    code_paths = (
        "src/futures_agent_os/research_experiment/lh_i_followup.py",
        "src/futures_agent_os/adapters/live_pilot_simulation.py",
        "src/futures_agent_os/adapters/tqsdk_strategy_agent.py",
        "src/futures_agent_os/adapters/tqsdk_owner_gate.py",
        "src/futures_agent_os/accounting_settlement/persistent_simulation.py",
    )
    grants = json.loads((ROOT / ".runtime/maint003/grant.json").read_text())
    output = []
    for instrument in sorted(INSTRUMENTS):
        with engine.connect() as connection, connection.begin():
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if connection.execute(text("SELECT current_database()")).scalar_one() != "fao_maint003_pilot":
                raise ValueError("publication is restricted to the local pilot database")
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            variety = "DCE.LH" if instrument.startswith("DCE.LH") else "DCE.I"
            grant = next(
                (
                    g
                    for g in grants["grants"]
                    if variety in g["varieties"]
                    and {"RESEARCH", "LOCAL_RAW_RETENTION"} <= set(g["allowed_uses"])
                    and g["environment"] == "LOCAL_ONLY"
                    and not g["redistribution_allowed"]
                    and datetime.fromisoformat(g["recorded_at"]) <= now < datetime.fromisoformat(g["effective_until"])
                ),
                None,
            )
            if grant is None:
                raise ValueError("current local research authorization is absent")
            reviews = _read_experimental_reviews(
                connection, account_id=account, instrument=instrument, decision_scope=SCOPE, as_of=now, limit=20
            )
            manifest = {
                "coverage_kind": "SELECTED_EVENTS_ONLY",
                "report_path": str(report.relative_to(ROOT)),
                "report_sha256": report_sha,
                "all_six_original_review_refs": sorted(original_refs),
                "grant_sha256": digest(grant),
                "owner_and_research_code": {path: file_sha(ROOT / path) for path in code_paths},
                "review_source_hashes": {item["review_ref"]: item["source_sha256"] for item in reviews},
                "ordinary_quote_policy": "RAM_ONLY_NO_COMPLETE_STREAM_RETAINED",
            }
            if {item["review_ref"] for item in reviews} != {
                item["review_ref"] for item in original_reviews if item["instrument"] == instrument
            }:
                raise ValueError("current original review sources differ from immutable report")
        request = digest({"contract": CONTRACT, "manifest": manifest, "instrument": instrument, "account_id": account})
        freeze_id = f"lh-i-followup-freeze:{request}"
        result_id = f"lh-i-followup-result:{request}"
        if not args.apply:
            proposed = freeze_followup(reviews, frozen_at=now.isoformat(), source_manifest=manifest)
            output.append(
                {
                    "freeze_event_ref": freeze_id,
                    "result_event_ref": result_id,
                    "proposed_freeze": proposed,
                    "published": False,
                    "assessment_executed": False,
                }
            )
            continue
        # Commit the freeze before executing even the coverage experiment.
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id": freeze_id})
            existing = connection.execute(
                text("SELECT payload FROM fao.maint003_event_evidence WHERE event_id=:id"), {"id": freeze_id}
            ).scalar_one_or_none()
            if existing is None:
                frozen_at = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
                frozen = freeze_followup(reviews, frozen_at=frozen_at.isoformat(), source_manifest=manifest)
                publish(
                    connection,
                    event_id=freeze_id,
                    instrument=instrument,
                    at=frozen_at,
                    payload={"mode": FREEZE_MODE, "artifact": frozen},
                )
            else:
                frozen = existing["artifact"]
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id": result_id})
            existing = connection.execute(
                text("SELECT payload FROM fao.maint003_event_evidence WHERE event_id=:id"), {"id": result_id}
            ).scalar_one_or_none()
            if existing is None:
                assessed_at = datetime.now(UTC).isoformat()
                result = assess_coverage(frozen, assessed_at=assessed_at)
                published_at = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
                publish(
                    connection,
                    event_id=result_id,
                    instrument=instrument,
                    at=published_at,
                    payload={"mode": RESULT_MODE, "freeze_event_ref": freeze_id, "artifact": result},
                )
            else:
                result = existing["artifact"]
        output.append(
            {
                "freeze_event_ref": freeze_id,
                "result_event_ref": result_id,
                "freeze_sha256": frozen["freeze_sha256"],
                "result": result,
                "published": True,
            }
        )
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
