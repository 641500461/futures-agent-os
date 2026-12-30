"""Independent disposable DB exercise; never accepts production DB names."""

import json
import os
from datetime import timedelta
from pathlib import Path
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from futures_agent_os.reference_market_data.proposal_reference import publish_reference, read_reference

url = os.environ["FAO_DATABASE_URL"]
assert make_url(url).database.startswith("fao_arch008_reference_review_")
e = create_engine(url)
records = json.loads(Path("evidence/arch-008/2026-11-17/reference-cost-inputs/sources/records.json").read_text())
with e.begin() as c:
    c.execute(text("SET LOCAL ROLE fao_business_owner"))
    refs = [publish_reference(c, r) for r in records]
    original = c.execute(
        text("SELECT reference_sha256,recorded_at FROM fao.contract_reference_parameter ORDER BY reference_sha256")
    ).all()
    assert refs == [publish_reference(c, r) for r in records]
    assert (
        original
        == c.execute(
            text("SELECT reference_sha256,recorded_at FROM fao.contract_reference_parameter ORDER BY reference_sha256")
        ).all()
    )
    assert c.execute(text("SELECT count(*) FROM fao.contract_reference_parameter")).scalar_one() == 2
for role in ["fao_runtime", "fao_agent_worker"]:
    with e.begin() as c:
        c.execute(text("SET TRANSACTION READ ONLY"))
        c.execute(text("SET LOCAL ROLE " + role))
        assert c.execute(text("SELECT current_user")).scalar_one() == role
        now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
        for r in records:
            got = read_reference(c, instrument=r["instrument"], decision_scope=r["decision_scope"], as_of=now)
            assert got["status"] == "AVAILABLE_REFERENCE" and got["published_at"] is None
            assert got["parameters"] == r["parameters"] and not got["execution_authority"]
            # Explicitly stale, even 100 years after acquisition, remains reusable.
            stale = read_reference(
                c, instrument=r["instrument"], decision_scope=r["decision_scope"], as_of=now + timedelta(days=36525)
            )
            assert stale["reference_sha256"] == got["reference_sha256"]
            before = read_reference(
                c, instrument=r["instrument"], decision_scope=r["decision_scope"], as_of=now - timedelta(days=36525)
            )
            assert before["status"] == "MISSING"
print(
    json.dumps(
        {
            "database": "DISPOSABLE",
            "roles": ["fao_business_owner", "fao_runtime", "fao_agent_worker"],
            "exact_rows": 2,
            "idempotent_import": True,
            "stale_reuse": True,
            "future_excluded": True,
            "status": "PASS",
        }
    )
)
e.dispose()
