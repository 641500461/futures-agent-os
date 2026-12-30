"""Explicit local role activation duration; never grants execution authority."""

from datetime import datetime
from typing import Any, Mapping

from .arch_shadow import utc


def activation_is_current(active: Mapping[str, Any], now: datetime) -> bool:
    """Missing expiry remains invalid; standing requires explicit SQL provenance."""
    start = datetime.fromisoformat(active["active_from"])
    if start.tzinfo is None or utc(now) < utc(start):
        return False
    until = active["active_until"]
    policy = active.get("duration_policy", "FINITE")
    if policy == "FINITE":
        if until is None:
            return False
        end = datetime.fromisoformat(until)
        return end.tzinfo is not None and utc(now) < utc(end)
    if policy != "STANDING_SIMULATION" or until is not None:
        return False
    authority = active.get("installed_authority", {})
    return (
        authority.get("mode") == "EXPLICIT_INSTALLED_STANDING_AUTHORITY"
        and "authority_expires_at" in authority
        and authority["authority_expires_at"] is None
        and all(
            authority.get(key)
            for key in (
                "config_version",
                "mandate_id",
                "mandate_version",
                "binding_id",
                "binding_version",
                "run_versions_sha256",
                "validated_at",
            )
        )
    )
