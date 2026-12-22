"""Read committed local trade reviews as bounded Main context, never qualification."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from futures_agent_os.shared_kernel import EntityId

from .arch_learning import digest, normalized


def _read_experimental_reviews(
    connection: Connection,
    *,
    account_id: str,
    instrument: str,
    decision_scope: str,
    as_of: datetime,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Preserve experimental provenance and exact owner/account/contract bounds.

    Historical derived reviews require their actual publication time. Their
    earlier trade timestamp cannot establish when a later review was available.
    New Main trades continue through the canonical ARCH learning worker.
    """
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("review cutoff must be timezone-aware")
    if type(limit) is not int or not 1 <= limit <= 20 or not decision_scope.strip():
        raise ValueError("review selection requires a scope and bounded limit")
    account = UUID(account_id.removeprefix("simulation_account_"))
    contract = instrument.upper()
    if connection.execute(text("SELECT to_regclass('fao.maint003_event_evidence')")).scalar_one() is None:
        return []
    rows = connection.execute(
        text("""SELECT event_id,event_at,payload FROM fao.maint003_event_evidence
        WHERE actual_contract=:instrument AND event_at<=:cutoff
        AND payload ? 'closed_reviews'
        ORDER BY event_at DESC,event_id DESC LIMIT 100"""),
        {"instrument": contract, "cutoff": as_of},
    ).mappings()
    selected: dict[str, dict[str, Any]] = {}
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        if payload.get("mode") not in {
            "LIVE_SOURCE_EXPERIMENTAL_SIMULATION",
            "LIVE_SOURCE_POST_TRADE_REVIEW",
        }:
            continue
        recorded = payload.get("review_recorded_at")
        if recorded is None:
            if payload["mode"] != "LIVE_SOURCE_EXPERIMENTAL_SIMULATION":
                continue
            available = row["event_at"]
        else:
            available = datetime.fromisoformat(str(recorded))
        if available.tzinfo is None or available.utcoffset() is None or available > as_of:
            continue
        for review in payload.get("closed_reviews", []):
            episode = review.get("episode_id", "")
            if not isinstance(episode, str) or not episode.startswith("maint003:"):
                continue
            try:
                plan = UUID(episode.removeprefix("maint003:"))
            except ValueError:
                continue
            if episode in selected:
                continue
            executions = [
                dict(item)
                for item in connection.execute(
                    text("""SELECT f.*,o.source_ref AS order_source_ref,o.plan_id,o.account_id,
                    o.multiplier,o.stop_price,o.accepted_at
                    FROM fao.grok_simulation_fill f
                    JOIN fao.grok_simulation_order o USING(order_id)
                    WHERE o.plan_id=:plan ORDER BY f.filled_at,f.fill_id"""),
                    {"plan": plan},
                ).mappings()
            ]
            if not executions or any(
                item["account_id"] != account
                or item["instrument"].upper() != contract
                or item["filled_at"] > available
                or item["accepted_at"] > available
                for item in executions
            ):
                continue
            entries = [item for item in executions if item["source_ref"] != "local-simulation:protection"]
            exits = [item for item in executions if item["source_ref"] == "local-simulation:protection"]
            if (
                not entries
                or not exits
                or sum((item["quantity"] for item in entries), Decimal(0))
                != sum((item["quantity"] for item in exits), Decimal(0))
            ):
                continue
            lots = [EntityId.deterministic("position_lot", "fill_" + str(item["fill_id"])).value for item in entries]
            if connection.execute(
                text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_lot WHERE lot_id=ANY(:lots))"),
                {"lots": lots},
            ).scalar_one():
                continue
            ledger = [
                dict(item)
                for item in connection.execute(
                    text("""SELECT l.* FROM fao.grok_simulation_ledger l
                    JOIN fao.grok_simulation_fill f USING(fill_id)
                    JOIN fao.grok_simulation_order o USING(order_id)
                    WHERE o.plan_id=:plan ORDER BY l.recorded_at,l.entry_id"""),
                    {"plan": plan},
                ).mappings()
            ]
            if not ledger or any(item["recorded_at"] > available for item in ledger):
                continue
            facts = normalized({"review": review, "executions": executions, "ledger": ledger})
            source_digest = digest(facts)
            selected[episode] = {
                "review_ref": f"trade-review:{episode}:{source_digest}",
                "source_episode_key": episode,
                "account_id": account_id,
                "instrument": contract,
                "decision_scope": decision_scope,
                "source_decision_scope": "maint003-live-pilot",
                "recorded_at": available.isoformat(),
                "source_event_ref": row["event_id"],
                "source_sha256": source_digest,
                "implementation_kind": "DETERMINISTIC_OWNER_FACT_REVIEW",
                "experimental_strategy": True,
                "qualification_changed": False,
                "activation_allowed": False,
                "facts": facts,
            }
            if len(selected) == limit:
                return list(reversed(list(selected.values())))
    return list(reversed(list(selected.values())))


def read_live_trade_reviews(
    connection: Connection,
    *,
    account_id: str,
    instrument: str,
    decision_scope: str,
    as_of: datetime,
    limit: int = 5,
) -> list[dict[str, Any]]:
    if as_of.tzinfo is None or as_of.utcoffset() is None or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("review selection requires aware cutoff and bounded limit")
    account = UUID(account_id.removeprefix("simulation_account_"))
    canonical = []
    if connection.execute(text("SELECT to_regclass('fao.arch_learning_episode')")).scalar_one() is not None:
        rows = connection.execute(
            text("""SELECT * FROM fao.arch_learning_episode WHERE account_id=:account
            AND instrument=:instrument AND reviewed_at<=:cutoff
            AND source->>'decision_scope'=:scope ORDER BY reviewed_at DESC,episode_key DESC LIMIT :limit"""),
            {
                "account": account,
                "instrument": instrument.upper(),
                "cutoff": as_of,
                "scope": decision_scope,
                "limit": limit,
            },
        ).mappings()
        for row in rows:
            facts = normalized({"source": row["source"], "review": row["review"], "reflection": row["reflection"]})
            source_digest = digest(facts)
            canonical.append(
                {
                    "review_ref": f"canonical-trade-review:{row['episode_key']}:{source_digest}",
                    "source_episode_key": row["episode_key"],
                    "account_id": account_id,
                    "instrument": instrument.upper(),
                    "decision_scope": decision_scope,
                    "source_decision_scope": decision_scope,
                    "recorded_at": row["reviewed_at"].isoformat(),
                    "source_event_ref": f"arch-learning-episode:{row['episode_key']}",
                    "source_sha256": source_digest,
                    "implementation_kind": "DETERMINISTIC_OWNER_FACT_REVIEW",
                    "experimental_strategy": False,
                    "qualification_changed": False,
                    "activation_allowed": False,
                    "facts": facts,
                }
            )
    experimental = _read_experimental_reviews(
        connection,
        account_id=account_id,
        instrument=instrument,
        decision_scope=decision_scope,
        as_of=as_of,
        limit=limit,
    )
    from .lh_i_followup_inputs import attach_followup

    experimental = attach_followup(connection, experimental, as_of=as_of)
    return sorted(
        canonical + experimental, key=lambda item: (datetime.fromisoformat(item["recorded_at"]), item["review_ref"])
    )[-limit:]


def _expanded_review_inputs(snapshot: dict[str, Any], reviews: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Decode the existing lossless model encoding before owner-fact validation.

    Reference paths are compared with their exact emitted positions, never
    interpreted as executable paths. Original source_sha256 values are retained;
    the caller still validates each recovered complete facts object and PIT scope.
    """
    table_key = "trade_review_research_reference_table"
    marker_key = "review_research_ref_index"
    markers = []
    for index, review in enumerate(reviews):
        facts = review.get("facts") if isinstance(review, dict) else None
        later = facts.get("later_research") if isinstance(facts, dict) else None
        if isinstance(later, dict) and marker_key in later:
            if set(later) != {marker_key}:
                raise ValueError("invalid trade review research reference marker")
            markers.append((index, later[marker_key]))
    if table_key not in snapshot:
        if markers:
            raise ValueError("trade review research reference table missing")
        return reviews
    table = snapshot[table_key]
    binding = snapshot.get("model_view_binding")
    if (
        not isinstance(table, dict)
        or set(table) != {"schema_version", "full_snapshot_ref", "values", "source_bindings", "encoding"}
        or table.get("schema_version") != "arch008-review-research-reference-view/1"
        or not isinstance(table.get("full_snapshot_ref"), str)
        or not table["full_snapshot_ref"]
        or not isinstance(binding, dict)
        or table["full_snapshot_ref"] != binding.get("full_snapshot_ref")
        or not isinstance(table.get("encoding"), str)
        or not table["encoding"]
        or not isinstance(table.get("values"), list)
        or not 1 <= len(table["values"]) <= 20
        or not isinstance(table.get("source_bindings"), list)
        or len(table["source_bindings"]) != len(table["values"])
    ):
        raise ValueError("invalid trade review research reference table")
    values = table["values"]
    paths: list[list[str]] = [[] for _ in values]
    expanded = deepcopy(reviews)
    for review_index, value_index in markers:
        if type(value_index) is not int or not 0 <= value_index < len(values):
            raise ValueError("invalid trade review research reference index")
        expanded[review_index]["facts"]["later_research"] = deepcopy(values[value_index])
        paths[value_index].append(f"trade_review_inputs[{review_index}].facts.later_research")
    for index, (value, source) in enumerate(zip(values, table["source_bindings"], strict=True)):
        if (
            not isinstance(value, dict)
            or marker_key in value
            or not isinstance(source, dict)
            or set(source) != {"sha256", "source_paths"}
            or source.get("sha256") != digest(value)
            or not paths[index]
            or source.get("source_paths") != paths[index]
        ):
            raise ValueError("trade review research reference binding mismatch")
    return expanded


def validate_trade_review_inputs(snapshot) -> list[dict[str, Any]]:
    """Keep model-visible review facts within the frozen owner snapshot."""
    raw = snapshot.get("trade_review_inputs", [])
    if not isinstance(raw, list) or len(raw) > 20:
        raise ValueError("invalid trade review inputs")
    raw = _expanded_review_inputs(snapshot, raw)
    seen = set()
    for item in raw:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("review_ref"), str)
            or item["review_ref"] in seen
            or item.get("account_id") != snapshot.get("account_id")
            or item.get("instrument") != str(snapshot.get("instrument", "")).upper()
            or item.get("decision_scope") != snapshot.get("decision_scope")
            or item.get("implementation_kind") != "DETERMINISTIC_OWNER_FACT_REVIEW"
            or item.get("activation_allowed") is not False
            or item.get("qualification_changed") is not False
            or not isinstance(item.get("facts"), dict)
            or item.get("source_sha256") != digest(item["facts"])
            or not isinstance(item.get("recorded_at"), str)
        ):
            raise ValueError("trade review scope or source facts differ from snapshot")
        recorded = datetime.fromisoformat(item["recorded_at"])
        cutoff = datetime.fromisoformat(str(snapshot["snapshot_at"]))
        if (
            recorded.tzinfo is None
            or recorded.utcoffset() is None
            or cutoff.tzinfo is None
            or cutoff.utcoffset() is None
            or recorded > cutoff
        ):
            raise ValueError("trade review was unavailable at snapshot cutoff")
        seen.add(item["review_ref"])
    return raw
