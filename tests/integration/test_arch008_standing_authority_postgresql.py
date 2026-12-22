"""Standing simulation sources through actual finite owner authorization chain.

Run only with a freshly migrated fao_arch004_shadow_standing_* database.
"""

from dataclasses import replace
import os
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from test_arch_004_plan_owner_postgresql import setup, simulation_db  # noqa: F401

URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="dedicated standing DB required")


@pytest.fixture
def standing(request):
    assert make_url(URL).database.startswith("fao_arch004_shadow_standing_")
    db, runtime, intent, current, sim = request.getfixturevalue("setup")
    # Rebuild synthetic fixture source authorities before any intent issuance.
    # Production activation appends successors; this fixture has no history.
    mandate = replace(current[0].mandate, expires_at=None)
    binding = replace(current[0].binding, expires_at=None)
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(
            text(
                "UPDATE fao.simulation_autonomy_mandate SET expires_at=NULL,environment='sim_prod',authority_sha256=:hash WHERE mandate_id=:id"
            ),
            {"id": mandate.mandate_id.value, "hash": mandate.authorization_hash},
        )
        c.execute(
            text("UPDATE fao.autonomy_mode_binding SET expires_at=NULL,binding_sha256=:hash WHERE binding_id=:id"),
            {"id": binding.binding_id.value, "hash": binding.binding_hash},
        )
    current[0] = replace(current[0], mandate=mandate, binding=binding)
    return db, runtime, intent, current


def test_standing_owner_consumes_once_and_derived_deadlines_remain_finite(standing):
    db, runtime, intent, current = standing
    result = runtime.submit("standing-owner", intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED", result
    assert runtime.submit("standing-owner", intent, now=current[0].market.as_of)["order_id"] == result["order_id"]
    with db.connect() as c:
        for table in ("authorization_basis", "risk_budget_reservation", "autonomy_gate_receipt"):
            row = c.execute(
                text(f"SELECT expires_at FROM fao.{table} WHERE plan_id=:id"), {"id": intent.plan.plan_id.value}
            ).one()
            assert row.expires_at is not None and row.expires_at <= intent.plan.expires_at.value
        assert (
            c.execute(
                text("SELECT receipt_status FROM fao.autonomy_gate_receipt WHERE plan_id=:id"),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == "CONSUMED"
        )


@pytest.mark.parametrize("fault", ["pause", "revoke", "health", "expired_intent"])
def test_standing_permission_preserves_other_gates(standing, fault):
    db, runtime, intent, current = standing
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        if fault == "pause":
            c.execute(text("UPDATE fao.grok_operator_control SET paused=true WHERE singleton"))
        elif fault == "revoke":
            c.execute(
                text(
                    "UPDATE fao.simulation_autonomy_mandate SET status='REVOKED',revocation_reason='operator test' WHERE mandate_id=:id"
                ),
                {"id": current[0].mandate.mandate_id.value},
            )
        elif fault == "health":
            c.execute(text("UPDATE fao.autonomy_health_permit SET permits=false"))
    now = intent.plan.expires_at if fault == "expired_intent" else current[0].market.as_of
    result = runtime.submit("standing-blocked", intent, now=now)
    assert result["outcome"] in {"DEFER", "REJECT"}, result
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_sql_expiry_cannot_retire_standing_sources_but_operator_can_revoke(standing):
    db, runtime, intent, current = standing
    m, b = current[0].mandate, current[0].binding
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            c.execute(
                text(
                    "SELECT fao.expire_simulation_autonomy_mandate(:id,:version,'system:expiry','clock','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
                ),
                {"id": m.mandate_id.value, "version": m.version},
            ).scalar_one()
            is False
        )
        assert (
            c.execute(
                text(
                    "SELECT fao.retire_autonomy_mode_binding(:id,:version,:account,'EXPIRED',clock_timestamp(),'system:expiry','clock','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
                ),
                {"id": b.binding_id.value, "version": b.version, "account": intent.plan.account_id.value},
            ).scalar_one()
            is False
        )
        assert (
            c.execute(
                text(
                    "SELECT fao.transition_simulation_autonomy_mandate(:id,:version,'REVOKED','user:owner','evidence:revoke','operator stop','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
                ),
                {"id": m.mandate_id.value, "version": m.version},
            ).scalar_one()
            is True
        )
    result = runtime.submit("sql-revoked-standing", intent, now=current[0].market.as_of)
    assert result["outcome"] in {"DEFER", "REJECT"}, result
