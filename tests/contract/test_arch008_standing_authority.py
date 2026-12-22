"""Standing authorization preserves scope, revocation, and finite intents."""

from dataclasses import replace
import pytest
from test_v0_014_autonomy_contracts import _at, _mandate, _binding, _request
from futures_agent_os.decision import BasisIssuanceRegistry, BindingStatus, MandateStatus


def test_standing_sources_remain_effective_without_extending_intents():
    mandate = replace(_mandate(), expires_at=None)
    binding = replace(_binding(mandate), expires_at=None)
    assert mandate.is_active_at(_at(100_000_000))
    assert binding.is_active_at(_at(100_000_000))
    basis = BasisIssuanceRegistry().issue(_request(mandate), mandate, _at())
    assert basis is not None
    assert basis.expires_at == _request(mandate).snapshot_expires_at
    assert mandate.authorization_hash != replace(mandate, expires_at=_at(60)).authorization_hash
    revoked = mandate.transition(MandateStatus.REVOKED, _at(100_000_000), actor_is_human=True, reason="operator stop")
    assert not revoked.is_active_at(_at(100_000_001))
    assert (
        not binding.pause(_at(1), reason="pause", actor="user:owner", evidence_ref="evidence:pause").mode
        == binding.mode
    )


def test_standing_authority_cannot_clock_expire():
    mandate = replace(_mandate(), expires_at=None)
    binding = replace(_binding(mandate), expires_at=None)
    with pytest.raises(ValueError, match="cannot expire"):
        replace(mandate, status=MandateStatus.EXPIRED)
    with pytest.raises(ValueError, match="cannot expire"):
        replace(binding, status=BindingStatus.EXPIRED)
    with pytest.raises(ValueError, match="expiry boundary"):
        binding.expire(_at(100_000_000))
    assert not replace(mandate, expires_at=_at(60)).is_active_at(_at(60))
    assert not replace(binding, expires_at=_at(50)).is_active_at(_at(50))
