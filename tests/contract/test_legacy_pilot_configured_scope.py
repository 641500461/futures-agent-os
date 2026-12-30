"""Legacy fact recovery accepts configured contracts while retaining account isolation."""

import pytest

from futures_agent_os.learning_review.legacy_pilot_reviews import LegacyPilotReviewPublisher
from futures_agent_os.shared_kernel import EntityId

ACCOUNT = str(EntityId.deterministic("simulation_account", "maint003-live-pilot-v1"))


def test_legacy_review_publisher_accepts_configured_third_contract():
    publisher = LegacyPilotReviewPublisher(
        account_id=ACCOUNT, instruments=("SHFE.cu2703", "DCE.M2701"), decision_scope="configured-simulation"
    )
    assert publisher.instruments == ("SHFE.CU2703", "DCE.M2701")


@pytest.mark.parametrize("instruments", ((), ("KQ.m@DCE.m",), ("DCE.M",), ("SHFE.CU701",), ("DCE.M2701", "DCE.m2701")))
def test_legacy_review_requires_exact_unique_configured_contracts(instruments):
    with pytest.raises(ValueError):
        LegacyPilotReviewPublisher(account_id=ACCOUNT, instruments=instruments, decision_scope="configured-simulation")


def test_legacy_review_retains_original_account_guard():
    with pytest.raises(ValueError, match="exact pilot account"):
        LegacyPilotReviewPublisher(
            account_id=str(EntityId.deterministic("simulation_account", "different")),
            instruments=("SHFE.CU2703",),
            decision_scope="configured-simulation",
        )
