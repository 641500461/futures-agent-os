"""Preview or publish missing reviews in the authorized LH/I pilot database."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from futures_agent_os.learning_review.legacy_pilot_reviews import LegacyPilotReviewPublisher
from futures_agent_os.shared_kernel import EntityId


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    parser.add_argument(
        "--apply", action="store_true", help="commit append-only review events; default rolls back preview"
    )
    args = parser.parse_args()
    url = make_url(args.database_url)
    if url.database != "fao_maint003_pilot" and not (url.database or "").startswith("fao_arch008_"):
        parser.error("only the authorized pilot or disposable fao_arch008_* databases are supported")
    publisher = LegacyPilotReviewPublisher(
        account_id=str(EntityId.deterministic("simulation_account", "maint003-live-pilot-v1")),
        instruments=("DCE.LH2701", "DCE.I2701"),
        decision_scope="main-lh-i-simulation",
    )
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            connection.execute(text("SET LOCAL lock_timeout='5s'"))
            connection.execute(text("SET LOCAL statement_timeout='30s'"))
            result = publisher.publish(connection, as_of=datetime.now(UTC))
            if args.apply:
                transaction.commit()
            else:
                transaction.rollback()
            print(
                json.dumps({"mode": "APPLIED" if args.apply else "ROLLED_BACK_PREVIEW", **result}, ensure_ascii=False)
            )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
