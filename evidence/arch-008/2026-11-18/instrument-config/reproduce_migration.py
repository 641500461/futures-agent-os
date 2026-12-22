"""Run after the generic-instrument integration test on a disposable migrated database only."""

import os
from pathlib import Path
import runpy

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

url = os.environ["FAO_GENERIC_INSTRUMENT_TEST_URL"]
engine = create_engine(url, hide_parameters=True)
assert (engine.url.database or "").startswith("fao_arch008_instrument_test_")
revision = runpy.run_path(str(next(Path("migrations/versions").glob("0038*.py"))))
connection = engine.connect()
with connection as c:
    c.execute(text("SET LOCAL statement_timeout='10s'"))
    assert c.execute(text("SELECT current_database()")).scalar_one() == engine.url.database
    check = text("SELECT count(*) FROM fao.research_bar_publication WHERE instrument='DCE.M2701'")
    assert c.execute(check).scalar_one() > 0
    ops = Operations(MigrationContext.configure(c))
    for migrate in (revision["downgrade"], revision["upgrade"]):
        migrate.__globals__["op"] = ops
    try:
        with c.begin_nested():
            revision["downgrade"]()
    except IntegrityError as exc:
        assert exc.orig.sqlstate == "23514"
    else:
        raise AssertionError("unsafe downgrade should refuse records")
    assert c.execute(check).scalar_one() > 0

    c.execute(text("SET LOCAL ROLE fao_business_owner"))
    c.execute(text("DELETE FROM fao.research_bar_publication"))
    c.execute(text("DELETE FROM fao.contract_reference_parameter"))
    c.execute(
        text("""INSERT INTO fao.research_bar_publication(
        dataset_id,instrument,source_ref,purpose,grant_sha256,manifest_sha256,content_hash,acquired_at,ingested_at,metadata)
        VALUES ('00000000-0000-4000-8000-000000003800','SHFE.AG2612','tqsdk:kline:v1',
        'RESEARCH','fixture','fixture','fixture',now(),now(),'{}')""")
    )
    c.execute(
        text("""INSERT INTO fao.contract_reference_parameter(
        reference_sha256,instrument,decision_scope,acquired_at,source_url,source_ref,payload)
        VALUES (repeat('a',64),'DCE.LH2701','main-lh-i-simulation',now(),'fixture','fixture','{}')""")
    )

    def rows():
        return [
            c.execute(text("SELECT row_to_json(x)::text FROM fao." + table + " x")).scalar_one()
            for table in ("research_bar_publication", "contract_reference_parameter")
        ]

    before = rows()
    revision["downgrade"]()
    revision["upgrade"]()
    assert rows() == before
    c.rollback()
engine.dispose()
print("PASS: downgrade refused with nonlegacy records, and legacy roundtrip preserved evidence.")
