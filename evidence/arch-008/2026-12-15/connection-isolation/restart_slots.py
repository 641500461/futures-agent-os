"""Audit fixed schedule slots. Explicitly distinguish source occurrences from calls.

This diagnostic uses retained metadata and a read-only connection. It does not
create a calendar, ask the provider for a quote or modify event identity.
"""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_shadow import digest


START = "2026-11-15T15:00:00+08:00"
END = "2026-12-16T00:31:00+08:00"
SCOPE = "main-lh-i-simulation"
START_NIGHT = datetime.fromisoformat("2026-12-15T00:00:00+08:00")
DAY = START_NIGHT + timedelta(days=1)
TARGET = DAY + timedelta(minutes=20)


def periods(anchor, values):
    def at(clock):
        hour, minute, second = map(int, clock.split(":"))
        return (anchor + timedelta(hours=hour, minutes=minute, seconds=second)).isoformat()

    return [[at(left), at(right)] for left, right in values]


def reconstruct(meta, symbol, offset):
    template = meta["templates"][symbol]
    rows = meta["rows"][offset : offset + 11]
    assert len(rows) == 11 and rows[0][0] == (START_NIGHT + timedelta(days=offset)).date().isoformat()
    assert [DAY.date().isoformat(), True] in rows
    contract = symbol.split(".")[1]
    night = periods(START_NIGHT, template["night"])
    identity = dict(
        schema_version="observed-source-periods-v2",
        actual_contract="SHFE." + contract.lower(),
        quote_source_ref="tqsdk:quote:v1",
        variety=["SHFE", contract[:2]],
        trading_date=DAY.date().isoformat(),
        source_period_templates=template,
        day_periods=periods(DAY, template["day"]),
        observed_night_periods=night,
        dated_source=dict(source_ref=meta["date_source"], rows=rows),
    )
    revision = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    source = f"tqsdk:quote:observed-source-periods-v2:{revision}:" + meta["date_source"]
    start, end = [datetime.fromisoformat(x).astimezone(UTC).isoformat() for x in night[0]]
    event = dict(
        instrument=symbol,
        trading_date=identity["trading_date"],
        session="provider-observed-night-1",
        start=start,
        end=end,
        source=source,
    )
    return source, digest(event)


def readback():
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=15000"},
    )
    try:
        with db.connect() as c, c.begin():
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
            assert c.scalar(text("SHOW transaction_read_only")) == "on"
            assert c.scalar(text("SELECT transaction_timestamp()")) >= datetime.fromisoformat(END)
            return c.execute(
                text("""
                WITH schedules AS (
                    SELECT run_id, created_at, trigger_payload AS p
                    FROM agent_checkpoint.v3_autonomy_workflow_run
                    WHERE trigger_payload->>'decision_scope'=:scope AND trigger_origin='SCHEDULE'
                    AND created_at>=:start AND created_at<:end
                )
                SELECT dense_rank() OVER(ORDER BY p->>'account_id',p->>'instrument',p->>'trading_date',
                    p->>'session',p->>'phase_start',p->>'phase_end',(p->>'scheduled_for')::timestamptz) AS grp,
                    (p->>'scheduled_for')::timestamptz AS slot, r.created_at, p->>'instrument' AS symbol,
                    p->>'calendar_sha256' AS revision, p->>'calendar_source_ref' AS source,
                    s.content->>'source' AS market, a.content->>'failure_code' AS failure,
                    (SELECT count(*) FROM agent_shadow.expert_trace t WHERE t.run_id=r.run_id
                        AND t.task_key<>'arch007:producer-claim' AND t.recorded_at<:end) AS roles
                FROM schedules r
                LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT' AND s.recorded_at<:end
                LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN' AND a.recorded_at<:end
                ORDER BY r.created_at
            """),
                dict(scope=SCOPE, start=datetime.fromisoformat(START), end=datetime.fromisoformat(END)),
            ).all()
    finally:
        db.dispose()


def audit(rows, meta):
    groups = {}
    for row in rows:
        groups.setdefault(row.grp, []).append(row)
    duplicates = [v for v in groups.values() if len(v) > 1]
    assert len(duplicates) == 4 and all(len(v) == len({r.revision for r in v}) == 2 for v in duplicates)
    assert all(r.roles == 0 for v in duplicates for r in v[1:])
    checks = {}
    for symbol in meta["templates"]:
        pair = [r for r in rows if r.symbol == symbol and r.slot == TARGET]
        assert len(pair) == 2 and pair[0].grp == pair[1].grp
        for i, r in enumerate(pair):
            assert reconstruct(meta, symbol, i) == (r.source, r.revision)
            assert r.roles == 0 and r.failure == "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED"
        assert pair[1].market == "expired_event"
        next_slot = [r for r in rows if r.symbol == symbol and r.slot == TARGET + timedelta(minutes=10)]
        assert len(next_slot) == 1 and next_slot[0].revision == pair[1].revision
        assert next_slot[0].market == "qualified_ram_q4_bid_ask_quotes" and next_slot[0].roles == 0
        checks[symbol] = dict(
            same_session_new_date_range_reconstructed=True,
            source_dates=[[meta["rows"][i][0], meta["rows"][i + 10][0]] for i in (0, 1)],
            old_slot=[
                dict(created=r.created_at.isoformat(), market=r.market, failure=r.failure, role_traces=r.roles)
                for r in pair
            ],
            following_slot=dict(
                created=next_slot[0].created_at.isoformat(),
                market=next_slot[0].market,
                role_traces=next_slot[0].roles,
                registrations=len(next_slot),
            ),
        )
    return dict(
        from_inclusive=START,
        to_exclusive=END,
        schedule_records=len(rows),
        nominal_keys_observed=len(groups),
        nominal_keys_with_multiple_records=len(duplicates),
        repeated_registrations_with_nonclaim_traces=0,
        same_slot_different_date_sources=checks,
        scope_note="SCHEDULE only, grouped by account, scope, instrument, trading date, session, phase and slot. The date-window reconstruction covers only the two December pairs.",
    )


if __name__ == "__main__":
    print(
        json.dumps(
            audit(readback(), json.loads(Path(__file__).with_name("restart-calendar.json").read_text())), indent=2
        )
    )
