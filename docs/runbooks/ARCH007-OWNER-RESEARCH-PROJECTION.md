# Installed canonical owner research snapshot

The installed scheduler now supplies OwnerResearchProjection to SourceQuoteReader.
Historical comparison and the original reader without this optional projector
retain their prior behavior. The projection does not create authorizations,
change balances, touch orders, refresh health, or call a model.

The installed reader starts READ ONLY REPEATABLE READ, then establishes one DB
observation cutoff and PostgreSQL MVCC snapshot before reading any data. Quotes,
learning inputs, account, lots, pending OPEN orders and risk reservation state
share that snapshot. The research snapshot_at explicitly becomes this cutoff;
trigger time/ref/hash remain unchanged. source_read_snapshot separately records
cutoff, MVCC identity and later materialization time. Observed facts are available
at the declared snapshot boundary, rather than being backdated to a prior trigger
or silently mixing a later account update into earlier quote facts. Future-dated
rows are not used. No row locks or owner mutations are involved.

Portfolio facts contain actual cash, realized PnL, fees, config hash, positions
with canonical position ID/version/stop and source fills, pending orders and
instrument exposures. Cash conservation is checked. With no lots, equity equals
actual cash (already reflecting realized PnL and fees). With lots, equity comes
from the existing canonical equity mark; current cash and each lot's quantity,
basis and multiplier must match its valuation_basis.lots. Every contributing mark
must be exact CONSUMED, same trading date, nonfuture and fresh within the existing
30-second policy. Missing/stale/inconsistent marks produce missing facts/DEFER;
a held position never silently falls back to equity=cash. Current protection
versions are included independently of unchanged monetary valuation basis.
Pending OPEN margin uses the canonical remaining fraction, avoiding a partial
fill counting both its filled position margin and the full original reservation.

Risk facts verify the actual risk_budget_authority against the configured
constitution ref/version/hash. reserved_risk uses the canonical SQL definition:
active HELD reservations with expiry after the cutoff. CONSUMED reservations
are not counted again as HELD; position stop risk and remaining pending OPEN
approved cap are separate fields. available_risk is temporary authority capacity
remaining, capped by the same per-request constitution/equity single-loss limits;
it is not a new allocation or a complete portfolio trade approval. Actual limits,
reservation states, producer generation, control pause/stop-present and JIT health
are visible separately. Stop tokens are not disclosed.

risk_status APPROVE means research capacity facts are computable. It explicitly
carries execution_authority=false and NOT_EVALUATED execution checks. In
particular, control paused or JIT health false does not erase genuine accounting
or risk facts and does not create trading permission. Missing or future risk
policy/state omits risk_facts and records the cause. The canonical owner still
re-reads all current execution/authorization/risk facts and applies every existing
gate to a complete typed intent.

The real positive integration now injects only clearly labelled synthetic market
research fields; portfolio/risk facts come entirely from this SQL projection.
Tests cover empty and held/partially-filled positions, fees/equity/versions,
HELD through actual persist_prepared_chain, CONSUMED/expired exclusions, missing/
future/stale truth, exact scope and a later concurrent account commit excluded by
RR. No OHLCV/volume/OI is fabricated in installed runtime.

Before deployment, root may run the read-only observer:

```
.venv/bin/python scripts/probe_arch007_owner_research.py \
 --database-url "$FAO_DATABASE_URL" --installed-runtime /absolute/installed.json \
 --output /absolute/private/owner-research-preview.json
```

This verifies installed binding and uses the actual service owner_constitution.
It requires an active pinned calendar base. Its record_type is
READ_ONLY_OWNER_RESEARCH_PREVIEW with model_called/trigger_created/owner_submitted
false and not_deployed_process_evidence true. It proves a reader preview only;
actual new-process snapshot/Main trace remains required after reviewed paused
service deployment. No new data authority, template, timer or strategy is added.

The persisted health row is exposed as last_admission_evaluation with record_type
LAST_ADMISSION_EVALUATION and its original stored_health_permit (including false,
recorded_at and state_version). current_intent_health is NOT_EVALUATED and
evaluation_mode is JIT_ON_COMPLETE_INTENT. It is historical admission state, not
a prerequisite for proposing research or proof of current permission. The reader
never updates that row. A complete intent still reaches the canonical JIT owner,
which evaluates current service/quote/authority facts and can grant or reject
admission. Tests separately prove unchanged false through read-only projection,
then a real positive JIT admission or an offline rejection. Control pause remains
an independent real execution guard; this semantic clarification never resumes it.
