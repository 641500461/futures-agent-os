# ARCH007 single producer simulation transition

The stable owner key is `(simulation account, decision_scope)`. Configuration
is a value of that key; every transition increments generation, including ABA
and rollback. Producer ownership never replaces Mandate, ModeBinding, qualified
runtime versions, current facts, preflight/sizing/reservation/final gate or Risk
Constitution. This remains single-user, trusted local research and simulation;
real order routing is disabled.

## Candidate and installation

`manage_arch_producer.py prepare` is read-only. Input requires explicit scope,
DAY/NIGHT sessions, delivery cutoff (not daily renewal), current exact runtime
hash, qualification ref, configuration hash and evidence ref. It reads the
existing account configuration and retains the AG2612 one-lot strategy policy.
Both TQ lowercase input and uppercase input normalize once to authoritative
`SHFE.AG2612`; no AU OPEN scope is added. Candidate contains new typed Mandate
and ModeBinding IDs/hashes. Review the candidate before root invokes `apply`.

```
.venv/bin/python scripts/manage_arch_producer.py prepare \
 --database-url "$FAO_DATABASE_URL" --candidate /absolute/private/candidate.json \
 --scope prod-ag2612-simulation --session DAY --session NIGHT \
 --expires-at 2026-12-01T00:00:00+08:00 \
 --run-versions EXACT_CURRENT_BUNDLE_HASH --qualified-ref qualified:arch007-14roles \
 --config-version REVIEWED_CONFIG_HASH --evidence-ref evidence:arch007-approved
```

`apply --candidate ... --database-url ...` requires paused control and unchanged
account configuration. It inserts canonical authorities and installs an
`internal-main / PAUSED_NEW_OPEN` producer. New health permit defaults false;
existing health expiry is never extended. It does not resume the account.
Use `transition` with explicit expected generation and ACTIVE/SHADOW/
PAUSED_NEW_OPEN to make later reviewed transitions. Concurrent CAS has one
winner. ACTIVE legacy resurrection is prohibited.

The installed runtime file schema is `arch007-installed-runtime/1`:
account_id (canonical simulation_account_UUID), decision_scope, strategy_ref
(existing grok-bot-discretionary-v1), config_version, mandate_id/mandate_version,
binding_id/binding_version, qualified_run_versions (exactly one current hash),
expert_registry, full_phase_registry, execution_policy, calendar_file (absolute
paths), calendar_sha256, instrument SHFE.AG2612, real_routing_enabled false.
The file does not grant authority; SQL records and current Q4 remain required.

Compute the hash using `runtime_versions(experts_path, full_path, policy_path)`
in `agent_orchestration/runtime_versions.py`. Manifest includes all exact 9+5
role profile identities, prompt/schema/runner identity, execution policy hash
and full-phase versions hash. Current payloads must match COMPLETED receipts.
Activate both registries for this exact account/scope/strategy separately.
Qualification is not activation. Temporary research activation with
`--active-minutes` keeps its default120 and maximum1440 minute limits. Installed
continuous activation instead uses explicit `--active-until` bounded by both
existing SQL Mandate/Mode expiries, with exact installed-runtime and read-only
authority validation; see [the activation runbook](../ARCH-003-EXPERT-SHADOW.md#installed-continuous-activation-arch-007).
Record actual expiry and existing authority references in deployment evidence.
This avoids daily manual renewal; there is no automatic renewal, new SQL authority
or legacy fallback. Expired activation still means DEFER.

The existing market service now accepts `--internal-config /absolute/file.json`.
It composes an independent background calendar scheduler with existing research
Main/experts, the new complete-plan Strategy/three reviews/Main, and canonical
plan owner. Q4 execution reader selects the exact contract snapshot with
as_of <= owner evaluation time; all existing freshness limits remain. Startup
recomputes full current qualifications outside owner locks. Owner transactions
compare frozen registry/policy digests without subprocess/model calls, and
recheck live workflow lease/token/expiry and producer generation under the same
control→account→producer lock order. Agent checkpoint and business truth remain
separate schemas.

Paused deployment still researches; NEW_OPEN remains blocked. SHADOW records a
complete comparison without orders. ACTIVE may submit only a complete qualified
intent. Missing OHLCV/volume/OI or owner research facts explicitly defers; sampled
bid/ask quotes are never presented as trade bars. No positive current trade is
claimed by qualification or by synthetic test outputs.

## Recovery, protection, legacy work

Existing capture/consume_snapshot continues on its own thread. Scheduler/model/
notification failures do not stop deterministic hard stops. Generation changes
cancel unfinished OPEN quantities, preserve lots/cash/ledger/market cursor, and
retain protection. Rollback is PAUSED_NEW_OPEN, never an automatic old Bot
reactivation. Existing control pause/resume guards still apply independently.

Old proposal.submit is stamped once on inbox insertion. Replaying an identical
request cannot refresh generation. Both old command processing and final
PersistentSimulation owner reject old/unmapped producers. Old research publish,
claim and expired-lease reclaim are revoked. Pending/claimed reports/reviews are
snapshotted into arch_legacy_work_transfer; their original status/claim/payload
remain unchanged. Delivery can claim/complete existing report work normally.
Channel sources expose exact `legacy-work:<work_id>` with account/scope and
original trading date when known; no fabricated completion/ack is written.

Learning and channel run independently using existing workers. For installed
DBs, learning uses `--installed-runtime FILE`; channel worker and pull CLI use
`--installed-config-version VERSION`. They require the exact installed producer
account/scope/config. Delivery is futures-agent-os Bot only, no Bot research
routine, and remains RECORDED until real exact-ID Bot pull/ack. Existing ARCH006
receipt levels and lease fencing are unchanged. Do not resume old timers.

## Reproduction and operational boundary

```
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch007_shadow_20261030_impl?host=/tmp' \
 .venv/bin/pytest -q tests/integration/test_arch_007_producer_postgresql.py
```

Only disposable evidence DBs may use the destructive test fixtures. Implementation
work does not migrate/restart/write production. Root owns backup, migration,
paused stop/start, current market/rule/grant verification, profile activation,
controlled simulation transition, actual Main trace and rollback evidence.
Internal episode export is INTERNAL_SIMULATION_EPISODE with canonical effects;
original research result remains readable and user summary states owner outcome.

Use `examples/arch007-installed-runtime.json` as a shape only; placeholders fail
closed. Pin a copied dated calendar release rather than the rolling file that
the market service rewrites. Record its exact hash and provenance. A new calendar
release requires reviewed config/generation update; no inferred weekday calendar.

For the initially paused production account, root's sequence is: review source
and candidate; snapshot/backup; use existing guarded stop (preserve stop token);
migrate head; apply reviewed candidate transaction while paused; install exact
registry activations/config/pinned calendar; start existing service with internal
config while NEW_OPEN stays paused; verify fresh exact-contract consumed Q4,
actual Main trace, pending work preservation and protection; only then perform
reviewed SHADOW/ACTIVE transition and existing owner guarded resume. If any gate
fails, retain PAUSED_NEW_OPEN and protection; no fallback old Bot producer.

If installed config/qualification initialization fails, only internal cognition
is disabled: control becomes paused, producer generation increments into
PAUSED_NEW_OPEN, the failure kind is retained in producer history and projected
as a CRITICAL producer-transition source. The existing market service still
runs capture, deterministic protection and guarded manual operator handling.
The P1 regression holds a real simulated lot, injects configuration failure,
then consumes a stop quote and proves the lot closes without the scheduler.

## Canonical health permit refresh

Installed owner admission calls `refresh_internal_health` after reading current
canonical authority/risk and exact consumed Q4. The publisher independently reads
DB time; no CLI accepts a `true` health value. It requires an ACTIVE internal
producer, unpaused/no-stop control, RUNNING service, heartbeat no more than ten
seconds old and not future, no open outage, exact consumed snapshot/hash, eligible
Q4, current qualification and unexpired Mandate/ModeBinding. Failure writes false.
A true permit expires at the earliest of five seconds, quote freshness, heartbeat
freshness and authority expiry. Missing permit rows are not created. Final owner
plan/basis expiry is reduced to this permit expiry; requested plan evidence is
unchanged. The update and order admission share the canonical owner transaction.
Bound installed owner time is taken from the DB after control/account locks.
Existing position protection does not consult this NEW_OPEN health permit.
