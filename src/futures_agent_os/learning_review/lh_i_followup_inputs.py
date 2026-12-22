"""Read later LH/I research without changing original trade-review publication."""

from copy import deepcopy
from typing import Any

from sqlalchemy import Connection, text

from .arch_learning import digest
from futures_agent_os.research_experiment.lh_i_followup import (
    CONTRACT,
    FREEZE_MODE,
    RESULT_MODE,
    aware,
    assess_coverage,
)


def attach_followup(connection: Connection, reviews: list[dict[str, Any]], *, as_of) -> list[dict[str, Any]]:
    """Use durable freeze+result events; a new envelope makes later availability explicit."""
    output = []
    for review in reviews:
        if review.get("source_decision_scope") != "maint003-live-pilot":
            output.append(review)
            continue
        rows = connection.execute(
            text("""SELECT event_id,event_at,payload FROM fao.maint003_event_evidence
            WHERE actual_contract=:instrument AND event_at<=:cutoff
            AND payload->>'mode'=:mode ORDER BY event_at DESC,event_id DESC LIMIT 20"""),
            {"instrument": review["instrument"], "cutoff": as_of, "mode": RESULT_MODE},
        ).mappings()
        updated = review
        for row in rows:
            payload = row["payload"]
            result = payload.get("artifact", {})
            freeze = (
                connection.execute(
                    text("""SELECT event_id,event_at,payload FROM fao.maint003_event_evidence
                WHERE event_id=:id AND actual_contract=:instrument AND event_at<=:cutoff
                AND payload->>'mode'=:mode"""),
                    {
                        "id": payload.get("freeze_event_ref"),
                        "instrument": review["instrument"],
                        "cutoff": row["event_at"],
                        "mode": FREEZE_MODE,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if freeze is None:
                continue
            frozen = freeze["payload"].get("artifact", {})
            try:
                if (
                    frozen.get("contract") != CONTRACT
                    or frozen.get("account_id") != review["account_id"]
                    or frozen.get("instrument") != review["instrument"]
                    or frozen.get("decision_scope") != review["decision_scope"]
                    or review["review_ref"] not in frozen.get("development_review_refs", [])
                    or aware(frozen["frozen_at"]) != freeze["event_at"]
                    or aware(result["assessed_at"]) > row["event_at"]
                    or row["event_at"] > as_of
                    or assess_coverage(frozen, assessed_at=result["assessed_at"]) != result
                ):
                    continue
            except KeyError, TypeError, ValueError:
                continue
            facts = deepcopy(review["facts"])
            facts["original_trade_review_provenance"] = {
                key: review[key] for key in ("review_ref", "source_event_ref", "source_sha256", "recorded_at")
            }
            facts["later_research"] = {
                "freeze_event_ref": freeze["event_id"],
                "freeze": frozen,
                "result_event_ref": row["event_id"],
                "result": result,
                "available_at": row["event_at"].isoformat(),
            }
            sha = digest(facts)
            updated = {
                **review,
                "facts": facts,
                "source_sha256": sha,
                "review_ref": f"trade-review-followup:{review['source_episode_key']}:{sha}",
                "recorded_at": row["event_at"].isoformat(),
                "source_event_ref": row["event_id"],
            }
            break
        output.append(updated)
    return output
