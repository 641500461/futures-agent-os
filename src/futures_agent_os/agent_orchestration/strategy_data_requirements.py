"""Versioned operator configuration of data applicability, never strategy activation.

Only the locally installed execution policy supplies contracts. Snapshot/model
claims cannot add contracts or waive requirements. Its existing runtime manifest
hash binds the complete configuration to a runtime bundle.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from .arch_shadow import digest, utc

VERSION = "arch008-strategy-data/1"
MANDATORY_ROLES = ("strategy", "pre_trade_critic", "portfolio", "risk_analyst")
FIELDS = frozenset({"quotes", "ohlcv", "volume", "open_interest"})
STRICT_LATEST_SUFFIX = "STRICT_LATEST_SUFFIX"
FRESH_PREVIOUS_PAIR_ON_ROLLOVER = "FRESH_PREVIOUS_PAIR_ON_ROLLOVER"


@dataclass(frozen=True)
class DataRequirement:
    field: str
    duration_seconds: int
    min_samples: int
    max_age_seconds: int

    def __post_init__(self):
        if self.field not in FIELDS or any(
            type(value) is not int or value < 1
            for value in (self.duration_seconds, self.min_samples, self.max_age_seconds)
        ):
            raise ValueError("UNKNOWN_OR_INVALID_STRATEGY_DATA_REQUIREMENT")


@dataclass(frozen=True)
class StrategyDataContract:
    strategy_ref: str
    strategy_version: str
    horizon: str
    instrument: str
    decision_scope: str
    requirements: tuple[DataRequirement, ...]
    requires_regime: bool
    requires_research: bool
    qualification_ref: str
    hypothesis_ref: str
    source: str
    purpose: str

    def __post_init__(self):
        if (
            any(
                not isinstance(value, str) or not value
                for value in (
                    self.strategy_ref,
                    self.strategy_version,
                    self.horizon,
                    self.instrument,
                    self.decision_scope,
                    self.qualification_ref,
                    self.hypothesis_ref,
                    self.source,
                    self.purpose,
                )
            )
            or self.purpose != "CURRENT_SIMULATION_PROPOSAL_ANALYSIS_ONLY"
            or type(self.requires_regime) is not bool
            or type(self.requires_research) is not bool
            or not self.requirements
            or any(not isinstance(item, DataRequirement) for item in self.requirements)
            or len({item.field for item in self.requirements}) != len(self.requirements)
        ):
            raise ValueError("EXPLICIT_NONEMPTY_STRATEGY_DATA_CONTRACT_REQUIRED")

    @property
    def binding(self):
        return {
            "hypothesis_ref": self.hypothesis_ref,
            "strategy_ref": self.strategy_ref,
            "strategy_version": self.strategy_version,
            "horizon": self.horizon,
            "scope": {"instrument": self.instrument, "decision_scope": self.decision_scope},
        }

    @property
    def roles(self):
        return tuple(
            role
            for role in ("market_regime", "research", *MANDATORY_ROLES)
            if role in MANDATORY_ROLES
            or role == "market_regime"
            and self.requires_regime
            or role == "research"
            and self.requires_research
        )


class StrategyDataRegistry:
    def __init__(
        self,
        contracts: tuple[StrategyDataContract, ...] = (),
        *,
        advisor_required=False,
        quote_window_boundary_mode: str = STRICT_LATEST_SUFFIX,
    ):
        if quote_window_boundary_mode not in (STRICT_LATEST_SUFFIX, FRESH_PREVIOUS_PAIR_ON_ROLLOVER):
            raise ValueError("INVALID_QUOTE_WINDOW_BOUNDARY_MODE")
        self.contracts = tuple(contracts)
        self.advisor_required = advisor_required
        self.quote_window_boundary_mode = quote_window_boundary_mode
        if len({digest(item.binding) for item in self.contracts}) != len(self.contracts):
            raise ValueError("AMBIGUOUS_STRATEGY_DATA_CONTRACT")

    @classmethod
    def from_policy(cls, policy):
        entries = policy.get("strategy_data_contracts", [])
        if not isinstance(entries, list):
            raise ValueError("INVALID_STRATEGY_DATA_REGISTRY")
        contracts = []
        for entry in entries:
            fields = dict(entry)
            fields["requirements"] = tuple(DataRequirement(**item) for item in fields["requirements"])
            # No implicit hypothesis defaults in installed configuration.
            if not all(fields.get(key) for key in ("hypothesis_ref", "source", "purpose")):
                raise ValueError("EXACT_HYPOTHESIS_DATA_CONTRACT_REQUIRED")
            contracts.append(StrategyDataContract(**fields))
        return cls(
            tuple(contracts),
            advisor_required=policy.get("mode") == "ADVISOR_REQUIRED",
            quote_window_boundary_mode=policy.get("quote_window_boundary_mode", STRICT_LATEST_SUFFIX),
        )

    def resolve(self, binding):
        return next((item for item in self.contracts if item.binding == binding), None)

    def assess(self, binding, snapshot):
        contract = self.resolve(binding)
        result: dict[str, Any] = {
            "version": VERSION,
            "binding": binding,
            "status": "NO_ELIGIBLE_CANDIDATE",
            "gaps": [],
            "required_roles": list(MANDATORY_ROLES),
        }
        if self.quote_window_boundary_mode != STRICT_LATEST_SUFFIX:
            result["quote_window_boundary_mode"] = self.quote_window_boundary_mode
        if contract is None:
            result["gaps"] = ["UNREGISTERED_STRATEGY_DATA_CONTRACT"]
            return result
        result.update(
            contract_sha256=digest(asdict(contract)),
            qualification_ref=contract.qualification_ref,
            source=contract.source,
            purpose=contract.purpose,
            required_roles=list(contract.roles),
        )
        if self.advisor_required:
            result["required_roles"].append("execution_advisor")
        gaps = result["gaps"]
        if (
            snapshot.get("instrument") != contract.instrument
            or snapshot.get("decision_scope") != contract.decision_scope
        ):
            gaps.append("STRATEGY_DATA_SCOPE_MISMATCH")
        if snapshot.get("source") != contract.source:
            gaps.append("STRATEGY_DATA_SOURCE_MISMATCH")
        for requirement in contract.requirements:
            try:
                facts = snapshot.get("research_fields", {}).get(requirement.field)
                if requirement.field == "quotes" and facts is None:
                    facts = _quote_facts(snapshot, requirement, boundary_mode=self.quote_window_boundary_mode)
                if not _sufficient(facts, requirement, snapshot):
                    gaps.append("NEED_MORE_DATA:" + requirement.field)
            except KeyError, TypeError, ValueError, ArithmeticError:
                gaps.append("INVALID_DATA_WINDOW:" + requirement.field)
        for item in snapshot.get("research_experiment_results", []):
            if item.get("binding") != binding:
                continue
            verdict = item.get("verdict")
            if verdict in {"NEED_MORE_DATA", "REJECT"}:
                gaps.append("BOUND_RESEARCH_" + verdict)
            if item.get("research_evidence", {}).get("status") == "INCOMPLETE":
                gaps.append("BOUND_RESEARCH_EVIDENCE_INCOMPLETE")
        result["status"] = "DATA_SUFFICIENT" if not gaps else "BLOCKED"
        return result


def _quote_facts(snapshot, requirement, *, boundary_mode=STRICT_LATEST_SUFFIX):
    """Adapt only the deterministic RAM ingress's declared sampled-quote format."""
    records = snapshot.get("research_quote_window", {}).get("records", [])
    facts = _quote_suffix_facts(snapshot, requirement, records)
    if (
        boundary_mode != FRESH_PREVIOUS_PAIR_ON_ROLLOVER
        or facts is None
        or _sufficient(facts, requirement, snapshot)
        or not records
    ):
        return facts
    # RAM buckets use receipt time. A quote just before a minute boundary can
    # therefore occupy the next bucket without supplying an event in that minute.
    # Only this boundary case may use an earlier, independently qualified suffix;
    # retain the original cutoff and all age/identity checks and never edit input.
    terminal = records[-1]
    minute = utc(datetime.fromisoformat(terminal["sample_minute"]))
    event = utc(datetime.fromisoformat(terminal["event_time"]))
    if (
        requirement.duration_seconds != 60
        or requirement.min_samples != 2
        or not minute - timedelta(minutes=1) <= event < minute
    ):
        return facts
    for end in range(len(records) - 1, requirement.min_samples - 1, -1):
        candidate = _quote_suffix_facts(snapshot, requirement, records[:end])
        if candidate is None:  # Invalid rows cannot be bypassed by searching farther back.
            return None
        if _sufficient(candidate, requirement, snapshot):
            return candidate
    return facts


def _quote_suffix_facts(snapshot, requirement, records):
    window = snapshot.get("research_quote_window", {})
    if (
        snapshot.get("source") != "qualified_ram_q4_bid_ask_quotes"
        or window.get("schema_version") != "arch008-live-quote-window/1"
        or window.get("is_trade_bar") is not False
        or window.get("requested_cutoff") != snapshot.get("snapshot_at")
        or window.get("instrument") != snapshot.get("instrument")
        or window.get("trading_date") != snapshot.get("trading_date")
        or window.get("session") != snapshot.get("session")
    ):
        return None
    cutoff = utc(datetime.fromisoformat(snapshot["snapshot_at"]))
    start, end = (utc(datetime.fromisoformat(snapshot[key])) for key in ("phase_start", "phase_end"))
    records = records[-requirement.min_samples :]
    if len({row.get("observation_sha256") for row in records}) != len(records):
        return None
    events = [utc(datetime.fromisoformat(row["event_time"])) for row in records]
    if any(left >= right for left, right in zip(events, events[1:])):
        return None
    for row in records:
        prices = [Decimal(row[key]) for key in ("bid_price", "ask_price")]
        sizes = [Decimal(row[key]) for key in ("bid_size", "ask_size")]
        if (
            any(not value.is_finite() or value <= 0 for value in prices)
            or prices[0] > prices[1]
            or any(not value.is_finite() or value < 0 for value in sizes)
        ):
            return None
        event, available, as_of = (
            utc(datetime.fromisoformat(row[key])) for key in ("event_time", "available_time", "as_of")
        )
        if (
            not row.get("source_ref")
            or not row.get("snapshot_sha256")
            or not row.get("observation_sha256")
            or row.get("bid_price") is None
            or row.get("ask_price") is None
            or not start <= event <= as_of < end
            or not available <= as_of <= cutoff
            or utc(datetime.fromisoformat(row["sample_minute"])) != as_of.replace(second=0, microsecond=0)
            or not timedelta(0) <= as_of - event <= timedelta(seconds=30)
        ):
            return None
    return {
        "purpose": "RESEARCH",
        "licensed": True,
        "is_trade_data": False,
        "instrument": window["instrument"],
        "source_ref": "qualified_ram_q4_bid_ask_quotes",
        "available_at": snapshot["snapshot_at"],
        "duration_seconds": 60,
        "decision_eligible": True,
        "permitted_uses": ["SIMULATION_DECISION"],
        "value": records,
        "sample_times": [row["sample_minute"] for row in records],
        "latest_at": records[-1]["event_time"] if records else None,
        "trading_day": window["trading_date"],
        "session_id": window["session"],
        "complete": True,  # Suffix completeness is checked below, not claimed for the full RAM window.
    }


def _sufficient(facts, requirement, snapshot):
    if not isinstance(facts, dict):
        return False
    cutoff = utc(datetime.fromisoformat(snapshot["snapshot_at"]))
    if (
        facts.get("purpose") != "RESEARCH"
        or facts.get("licensed") is not True
        or facts.get("is_trade_data") is not (requirement.field != "quotes")
        or facts.get("instrument") != snapshot.get("instrument")
        or not facts.get("source_ref")
        or facts.get("complete") is not True
        or facts.get("duration_seconds") != requirement.duration_seconds
        or facts.get("trading_day") != snapshot.get("trading_day", snapshot.get("trading_date"))
        or facts.get("session_id") != snapshot.get("session_id", snapshot.get("session"))
        or not facts.get("trading_day")
        or not facts.get("session_id")
        or facts.get("decision_eligible") is not True
        or "SIMULATION_DECISION" not in facts.get("permitted_uses", [])
        or utc(datetime.fromisoformat(facts["available_at"])) > cutoff
        or not isinstance(facts.get("value"), list)
        or len(facts["value"]) != len(facts.get("sample_times", []))
        or len(facts["value"]) < requirement.min_samples
    ):
        return False
    times = [utc(datetime.fromisoformat(value)) for value in facts["sample_times"][-requirement.min_samples :]]
    # Check only the newest sufficient suffix: an earlier gap does not poison a new window.
    suffix = times[-requirement.min_samples :]
    latest = utc(datetime.fromisoformat(facts.get("latest_at") or suffix[-1].isoformat()))
    if "phase_start" in snapshot or "phase_end" in snapshot:
        start, end = (utc(datetime.fromisoformat(snapshot[key])) for key in ("phase_start", "phase_end"))
        if not all(start <= value < end for value in suffix) or not start <= latest < end:
            return False
    return (
        all(left < right for left, right in zip(times, times[1:]))
        and all(value <= cutoff for value in times)
        and suffix[-1] <= latest < suffix[-1] + timedelta(seconds=requirement.duration_seconds)
        and timedelta(0) <= cutoff - latest <= timedelta(seconds=requirement.max_age_seconds)
        and all(
            right - left == timedelta(seconds=requirement.duration_seconds) for left, right in zip(suffix, suffix[1:])
        )
    )
