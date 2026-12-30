"""Layered, read-only readiness diagnostics for TqSdk varieties.

The diagnostic deliberately distinguishes source identity from source-use
rights and complete trading rules.  A successful login or contract probe can
therefore never become decision or execution authority by accident.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Mapping

from futures_agent_os.shared_kernel import RecordedAt

from .tqsdk_contract_metadata import TqContractMetadataCandidate, _RULE_GAPS
from .tqsdk_quotes import _identity
from .tqsdk_reference_gate import TqReferenceReleaseCheck
from .tqsdk_use_admission import TqSourceUseGrant, TqUse


REQUIRED_VARIETIES = ("SHFE.RB", "DCE.I", "CZCE.MA")
_SIMULATION_USES = frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION))


@dataclass(frozen=True, slots=True)
class TqVarietyReadiness:
    """Readiness of one actual-contract candidate, without trading authority."""

    requested_symbol: str
    variety: str
    actual_contract: str
    identity_ready: bool
    source_use_grant_present: bool
    source_use_grant_effective: bool
    simulation_use_granted: bool
    rules_eligible: bool
    decision_eligible: bool
    execution_authority: bool
    unresolved_rule_fields: tuple[str, ...]
    blockers: tuple[str, ...]
    grant_content_sha256: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "requested_symbol": self.requested_symbol,
            "variety": self.variety,
            "actual_contract": self.actual_contract,
            "identity_ready": self.identity_ready,
            "source_use_grant_present": self.source_use_grant_present,
            "source_use_grant_effective": self.source_use_grant_effective,
            "simulation_use_granted": self.simulation_use_granted,
            "rules_eligible": self.rules_eligible,
            "decision_eligible": self.decision_eligible,
            "execution_authority": self.execution_authority,
            "unresolved_rule_fields": list(self.unresolved_rule_fields),
            "blockers": list(self.blockers),
            "grant_content_sha256": self.grant_content_sha256,
        }


@dataclass(frozen=True, slots=True)
class TqThreeVarietyReadiness:
    """Aggregate readiness for an explicitly selected diagnostic universe."""

    varieties: tuple[TqVarietyReadiness, ...]
    missing_varieties: tuple[str, ...]
    duplicate_varieties: tuple[str, ...]
    registry_id: str
    registry_content_sha256: str
    required_varieties: tuple[str, ...]

    @property
    def identity_ready(self) -> bool:
        return not (self.missing_varieties or self.duplicate_varieties) and all(
            item.identity_ready for item in self.varieties
        )

    @property
    def source_use_grant_present(self) -> bool:
        return self.identity_ready and all(item.source_use_grant_present for item in self.varieties)

    @property
    def rules_eligible(self) -> bool:
        return self.identity_ready and all(item.rules_eligible for item in self.varieties)

    @property
    def decision_eligible(self) -> bool:
        return self.identity_ready and all(item.decision_eligible for item in self.varieties)

    @property
    def execution_authority(self) -> bool:
        # This project never grants real-order authority.  Local simulation
        # still requires a separate deterministic owner/simulation path.
        return False

    @property
    def simulation_ready(self) -> bool:
        return self.decision_eligible

    @property
    def ready(self) -> bool:
        return self.simulation_ready

    def to_dict(self) -> dict[str, object]:
        blockers = list(self.missing_varieties)
        if self.duplicate_varieties:
            blockers.append("duplicate_variety_candidates")
        for item in self.varieties:
            blockers.extend(f"{item.variety}:{blocker}" for blocker in item.blockers)
        return {
            "status": "READINESS_READY" if self.ready else "READINESS_FAIL_CLOSED",
            "required_varieties": list(self.required_varieties),
            "identity_ready": self.identity_ready,
            "source_use_grant_present": self.source_use_grant_present,
            "rules_eligible": self.rules_eligible,
            "decision_eligible": self.decision_eligible,
            "simulation_ready": self.simulation_ready,
            "execution_authority": self.execution_authority,
            "missing_varieties": list(self.missing_varieties),
            "duplicate_varieties": list(self.duplicate_varieties),
            "blockers": blockers,
            "registry_id": self.registry_id,
            "registry_content_sha256": self.registry_content_sha256,
            "varieties": [item.to_dict() for item in self.varieties],
        }


def assess_tq_variety_readiness(
    candidate: TqContractMetadataCandidate,
    *,
    grants: tuple[TqSourceUseGrant, ...] = (),
    as_of: RecordedAt | None = None,
) -> TqVarietyReadiness:
    """Assess one candidate without manufacturing missing rule values."""

    if not isinstance(candidate, TqContractMetadataCandidate):
        raise TypeError("readiness requires a validated TqContractMetadataCandidate")
    if not isinstance(grants, tuple) or any(not isinstance(item, TqSourceUseGrant) for item in grants):
        raise TypeError("readiness grants must be a typed tuple")
    effective_at = as_of or RecordedAt.from_datetime(datetime.now(UTC))
    exchange, variety_code, is_main = _identity(candidate.actual_contract)
    variety = f"{exchange.value}.{variety_code}"
    blockers: list[str] = []
    if is_main:
        blockers.append("actual_contract_is_main")
    matching = tuple(grant for grant in grants if grant.source_ref == "tqsdk:quote:v1" and variety in grant.varieties)
    if len(matching) > 1:
        blockers.append("ambiguous_source_use_grant")
    grant = matching[0] if len(matching) == 1 else None
    present = bool(matching)
    effective = bool(grant is not None and grant.recorded_at.value <= effective_at.value < grant.effective_until.value)
    simulation_granted = bool(grant is not None and _SIMULATION_USES.issubset(grant.allowed_uses))
    if not present:
        blockers.append("source_use_grant_missing")
    elif not effective:
        blockers.append("source_use_grant_not_effective")
    if not simulation_granted:
        blockers.append("simulation_use_not_granted")
    unresolved = tuple(_RULE_GAPS)
    if unresolved:
        blockers.append("complete_contract_rules_missing")
    rules_eligible = not unresolved
    decision_eligible = rules_eligible and effective and simulation_granted and not blockers
    if not decision_eligible and "decision_not_eligible" not in blockers:
        blockers.append("decision_not_eligible")
    return TqVarietyReadiness(
        candidate.requested_symbol,
        variety,
        candidate.actual_contract,
        True,
        present,
        effective,
        simulation_granted,
        rules_eligible,
        decision_eligible,
        False,
        unresolved,
        tuple(dict.fromkeys(blockers)),
        grant.content_sha256 if grant is not None else None,
    )


def apply_tq_reference_release(
    readiness: TqVarietyReadiness,
    reference: TqReferenceReleaseCheck,
) -> TqVarietyReadiness:
    """Upgrade only the rule/calendar layer after exact authority resolution."""

    if not isinstance(readiness, TqVarietyReadiness) or not isinstance(reference, TqReferenceReleaseCheck):
        raise TypeError("readiness reference upgrade requires typed inputs")
    if readiness.actual_contract.upper() != reference.actual_contract.upper():
        raise ValueError("reference release applies to a different actual contract")
    blockers = [
        blocker
        for blocker in readiness.blockers
        if blocker not in {"complete_contract_rules_missing", "decision_not_eligible"}
    ]
    blockers.extend(f"reference:{blocker}" for blocker in reference.blockers)
    if not reference.ready:
        blockers.append("complete_contract_rules_missing")
    source_ready = (
        readiness.source_use_grant_present and readiness.source_use_grant_effective and readiness.simulation_use_granted
    )
    decision_eligible = source_ready and reference.ready
    if not decision_eligible:
        blockers.append("decision_not_eligible")
    unresolved = () if reference.ready else readiness.unresolved_rule_fields
    if not source_ready and "source_data_use_terms" not in unresolved:
        unresolved = ("source_data_use_terms", *unresolved)
    if source_ready:
        unresolved = tuple(field for field in unresolved if field != "source_data_use_terms")
    return replace(
        readiness,
        rules_eligible=reference.ready,
        decision_eligible=decision_eligible,
        unresolved_rule_fields=unresolved,
        blockers=tuple(dict.fromkeys(blockers)),
    )


def apply_tq_reference_releases(
    report: TqThreeVarietyReadiness,
    checks: Mapping[str, TqReferenceReleaseCheck],
) -> TqThreeVarietyReadiness:
    """Apply exact-contract reference checks to an aggregate readiness report."""

    if not isinstance(report, TqThreeVarietyReadiness) or not isinstance(checks, Mapping):
        raise TypeError("reference upgrades require a readiness report and mapping")
    upgraded = tuple(
        apply_tq_reference_release(item, checks[item.actual_contract.upper()])
        if item.actual_contract.upper() in checks
        else item
        for item in report.varieties
    )
    return TqThreeVarietyReadiness(
        upgraded,
        report.missing_varieties,
        report.duplicate_varieties,
        report.registry_id,
        report.registry_content_sha256,
        report.required_varieties,
    )


def build_tq_readiness(
    candidates: tuple[TqContractMetadataCandidate, ...],
    *,
    required_varieties: tuple[str, ...],
    registry_id: str,
    registry_content_sha256: str,
    grants: tuple[TqSourceUseGrant, ...] = (),
    as_of: RecordedAt | None = None,
) -> TqThreeVarietyReadiness:
    """Build an aggregate report and fail closed on missing/duplicate varieties."""

    if not isinstance(candidates, tuple) or any(
        not isinstance(item, TqContractMetadataCandidate) for item in candidates
    ):
        raise TypeError("readiness candidates must be a typed tuple")
    if not isinstance(registry_id, str) or not registry_id:
        raise ValueError("readiness requires a registry id")
    if not isinstance(registry_content_sha256, str) or len(registry_content_sha256) != 64:
        raise ValueError("readiness requires a registry content hash")
    if not required_varieties or len(set(required_varieties)) != len(required_varieties):
        raise ValueError("readiness requires unique explicit varieties")
    reports = tuple(assess_tq_variety_readiness(item, grants=grants, as_of=as_of) for item in candidates)
    by_variety: dict[str, list[TqVarietyReadiness]] = {}
    for report in reports:
        by_variety.setdefault(report.variety, []).append(report)
    missing = tuple(variety for variety in required_varieties if variety not in by_variety)
    duplicates = tuple(sorted(variety for variety, items in by_variety.items() if len(items) > 1))
    return TqThreeVarietyReadiness(
        reports, missing, duplicates, registry_id, registry_content_sha256, required_varieties
    )


def build_tq_three_variety_readiness(candidates, **kwargs) -> TqThreeVarietyReadiness:
    """Reproduce the original LOCAL-008 three-variety acceptance probe."""
    return build_tq_readiness(candidates, required_varieties=REQUIRED_VARIETIES, **kwargs)


def load_tq_source_use_grants(path: Path) -> tuple[TqSourceUseGrant, ...]:
    """Load operator-reviewed grant metadata without ever accepting credentials."""

    if not isinstance(path, Path):
        raise TypeError("grant path must be a Path")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping) or set(payload) != {"grants"}:
        raise ValueError("grant file must contain only a grants list")
    raw_grants: object = payload["grants"]
    if not isinstance(raw_grants, list) or not raw_grants:
        raise ValueError("grant file must contain a non-empty grants list")
    parsed: list[TqSourceUseGrant] = []
    required_fields = {
        "source_ref",
        "varieties",
        "allowed_uses",
        "evidence_ref",
        "evidence_sha256",
        "recorded_at",
        "effective_until",
        "redistribution_allowed",
        "environment",
    }
    for raw in raw_grants:
        if not isinstance(raw, Mapping) or set(raw) != required_fields:
            raise ValueError("grant entries must be objects")
        try:
            uses = raw["allowed_uses"]
            varieties = raw["varieties"]
            source_ref = raw["source_ref"]
            evidence_ref = raw["evidence_ref"]
            evidence_sha256 = raw["evidence_sha256"]
            recorded_at = raw["recorded_at"]
            effective_until = raw["effective_until"]
            redistribution_allowed = raw["redistribution_allowed"]
            environment = raw["environment"]
            if (
                not isinstance(source_ref, str)
                or not isinstance(evidence_ref, str)
                or not isinstance(evidence_sha256, str)
                or not isinstance(recorded_at, str)
                or not isinstance(effective_until, str)
                or not isinstance(redistribution_allowed, bool)
                or not isinstance(environment, str)
            ):
                raise ValueError("grant scalar fields have invalid types")
            if (
                not isinstance(uses, list)
                or not isinstance(varieties, list)
                or any(not isinstance(item, str) for item in (*uses, *varieties))
            ):
                raise ValueError("grant varieties and allowed_uses must be lists")
            parsed.append(
                TqSourceUseGrant(
                    source_ref,
                    frozenset(varieties),
                    frozenset(TqUse(item) for item in uses),
                    evidence_ref,
                    evidence_sha256,
                    RecordedAt.parse(recorded_at),
                    RecordedAt.parse(effective_until),
                    redistribution_allowed,
                    environment,
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid TqSdk source-use grant file") from error
    return tuple(parsed)


__all__ = [
    "REQUIRED_VARIETIES",
    "TqThreeVarietyReadiness",
    "TqVarietyReadiness",
    "assess_tq_variety_readiness",
    "apply_tq_reference_release",
    "apply_tq_reference_releases",
    "build_tq_readiness",
    "build_tq_three_variety_readiness",
    "load_tq_source_use_grants",
]
