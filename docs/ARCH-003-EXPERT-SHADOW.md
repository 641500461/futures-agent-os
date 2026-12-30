# ARCH-003 expert shadow runtime

This is a new explicit version of the ARCH-002 read-only entry. It has no order,
account mutation, risk permission, or execution owner port. Product roles use
`gpt-6.1-sol / low`; development/review routing is recorded separately.

`run_arch_shadow_service.py run --expert-config REGISTRY --execution-policy POLICY`
retains the existing calendar/source ingress, 30-second source check, 180-second
fenced workflow lease, independent checkpoint database, idempotent summary outbox,
and zero order boundary. Without the new option the ARCH-002 path is unchanged.
The final decision remains only `NO_TRADE` or `DEFER`. `candidate_ready` means the
research expert evidence passed this graph; it grants no execution qualification.
ARCH-004 must construct and validate a full TradePlan with deterministic owners.

## Profiles and activation

### Strategy-specific data applicability (ARCH-008, 2026-11-12)

Revision 6 of Main selection/synthesis, Strategy, Market Regime and Research
supports `arch008-strategy-data/1`. Only the installed execution policy may
register a contract with an exact hypothesis, strategy/version, instrument,
decision scope and horizon. The policy content hash is part of the qualified
runtime bundle. Snapshot/model-supplied empty requirements or a different
binding cannot waive this contract. Revisions 1–5 retain their original prompt
and behavior; changing the five affected profiles requires real qualification
and a separate same-scope version/activation update.

A contract declares its required fields, sampling duration, minimum sample
count, age and applicable Regime/Research dependencies. Missing, unregistered,
future, wrong-session or otherwise ineligible data blocks that contract only.
A newly sufficient contiguous suffix can recover after an older gap without
reconstructing the entire day. Quote observations do not satisfy trade bars,
volume or open interest requirements. The installed LH/I current-quote data
contracts require two consecutive minute buckets and a latest source observation
within 90 seconds, in the same actual contract/trading date/continuous session.
This is a sampled research-input rule; it is neither the frozen persistence
experiment's minute-boundary clock nor the owner's 30-second execution gate.

Independent background Research/Regime branches retain their real DEFER, failed
or missing results. They do not gate a candidate that does not depend on them.
Required Strategy, independent Pre-trade Critic, Portfolio and Risk opinions
still gate every candidate; registered `ADVISOR_REQUIRED` execution policy also
requires its advisor. A contract that does require Regime or Research cannot
ignore that role's failure or blocking opinion. Exact bound research rejection
and incomplete evidence remain restrictions on the applicable candidate.

The complete-plan stage independently re-resolves the same trusted policy and
data assessment. A candidate's self-reported role list or data assessment has no
authority. Complete independent plan reviews, producer fencing, JIT market and
account facts, risk checks, owner sizing and persistent protection remain intact.
Data sufficiency grants no order permission or performance qualification. These
two contracts refine the existing `grok-bot-discretionary-v1` proposal protocol;
they do not promote the old imbalance experiment or activate another strategy.

Current workflow `OPPORTUNITY_SCAN` artifacts retain `strategy_data_assessments`,
the selected `strategy_data_assessment`, `strategy_data_policy_sha256`, actual
background outcomes, traces and references. The operator overview must project
these actual artifacts, not invent an `EXPERT_RESULT` artifact kind. An absent
current-run assessment is unobserved, not a global research prohibition.

Use `scripts/manage_arch_experts.py qualify --registry REGISTRY --context CONTEXT
--runner-binary ABSOLUTE_BINARY`. Context must include `snapshot.purpose=RESEARCH`
and immutable `allowed_refs`. Frozen historical research inputs are permitted for
qualification and must retain original timestamps. The independent qualification
deadline defaults to 60 seconds; actual graph turns use the smaller of the qualified profile budget and
the remaining graph/fan-in deadline. Failed qualification remains DEFERRED.

A separate `activate` command requires `--account-id`, `--decision-scope`, and a
bounded `--active-minutes` (default 120, maximum 1440) for temporary research.
Installed continuous simulation may instead use the explicit authority-bounded
`--active-until` workflow below. Activation is only SHADOW; it does not activate a
strategy, alter a production account, change a Bot, or modify global model config.
Every role has an exact prompt/schema/toolset/binary/version/model/effort binding. A changed reported runner version requires a new explicit profile revision and fresh qualification even when a launcher file hash stays unchanged. Use `--revision N` and `--timeout-seconds N` to make changes reviewable; never relabel an old receipt. The
registry revalidates the stored provider receipt, tokens, output references, and
activation scope before use and again at completion. No fallback model exists.

## Bounded graph and provenance

Main select and Main synthesize have distinct profiles. Main chooses the smallest
role set. A strategy request or CANDIDATE expands to Regime, Research, Strategy,
pre-trade Critic, Portfolio and Risk Analyst. Research consumes Regime; Strategy
consumes both; Critic sees Strategy; Portfolio sees Strategy and Critic; Risk sees
Regime, Strategy and Portfolio. Execution Advisor follows Risk when the supplied
policy requires comparison. `v3_parallel.StructuredParallelOrchestrator` enforces
roles, PIT refs, task budgets, dependency failures, and conflicts. Catalog 1.6,
ArtifactRef, StructuredArtifact, ArtifactClaim, SpecialistOutput and the existing
StrategyCandidate/ProtectionIntent contracts are reused. This path does not alter
the separate MVP-R-005 single Research Agent experiment or optional research Critic.

Each call saves the exact input, bindings, source IDs, parent run, budget, deadline,
provider receipt, actual output, counter evidence, unknowns, warnings, confidence
and expiry. Reference `created_at/as_of` use the frozen evidence cutoff required
by the existing v3 fan-in contract; actual production wall times are separately
saved as `started_at/finished_at` and journal `recorded_at`. They must not be read
as a claim that model output existed historically.

The whole graph reserves 120 seconds inside the existing 180-second lease; the
specialist fan-in gets 65 seconds, at most 7 roles/3 parallel/7 dependency rounds,
140000 tokens, zero tools. Two Main turns allow at most 40000 additional tokens.
Every provider request receives the smaller of its profile timeout and
remaining graph deadline (with a finalization reserve); specialist requests also
respect their remaining 65-second fan-in window. Specialist task timers use that
65-second bound, so there is no separate artificial 20-second cancellation cap. Late writers must
still pass the original run fence, lease and graph deadline. Timeout/failure is
visible DEFER. No lease is enlarged to hide a long-running graph.

`agent_shadow.expert_trace` stores each committed phase independently, keyed by
run and role. Recovery consumes saved receipts and does not repeat their provider
calls. Request hashes include frozen inputs and exact profiles; differing inputs
are rejected. Fan-in wall timings are audit metadata and normalized only in the
Main request hash; reference ordering is deterministic. Usage distinguishes
original token receipts from new and reused provider turns. A crash before a
provider result is committed can repeat a read-only model call; no side-effecting
tools are available.

## Data and policy limitations

The current consumed quote reader supplies sampled bid/ask facts, with no actual
OHLCV, volume, OI, portfolio snapshot or risk preflight. Its real-source candidate
therefore DEFERs when those fields are needed. Strategy requirements default to
all three trade-data fields; supplied records must explicitly establish RESEARCH
purpose, licence, trade-data origin, source and PIT availability. Quote buckets
cannot satisfy them. Portfolio/risk snapshots must contain actual values and
match account, scope, schema and PIT cutoff (no older than 30 seconds); metadata
alone is rejected. No new business truth service was created here.

A DETERMINISTIC policy is a supplied operator research policy with policy_ref,
positive version and registration declaration. It produces an auditable advisor
skip. ADVISOR_REQUIRED additionally identifies at least two registered algorithms
and invokes its distinct profile. These records are labelled
`RESEARCH_SHADOW_ONLY_NO_EXECUTION_AUTHORITY`: the JSON declaration is not proof
of executable governance activation, and does not permit orders. ARCH-004 must
resolve an actual owner/governance execution policy and activation before execution.
Missing/invalid policy prevents candidate readiness. Required experts' NO_TRADE,
DEFER, HIGH severity, Critic REVISE/REJECT/DEFER, dependency failure or any unresolved
structured conflict deterministically prevents Main overriding the block.

## Evidence interpretation

Fixture tests prove graph/fencing/replay mechanisms only. Dedicated PostgreSQL
integration uses `fao_arch003_shadow_20261025_impl`, migrated from empty. Real
provider qualification artifacts explicitly distinguish successful calls, observed
deadline failures, frozen historical context and any interrupted diagnostic run.
A successful transport test alone is not activation or a current autonomous cycle.


## Installed continuous activation (ARCH-007)

A continuously authorized installation must not require daily manual role renewal.
Both `manage_arch_experts.py activate` and `manage_arch_full_phase.py activate`
accept `--active-until ISO_TIMESTAMP` instead of `--active-minutes`. This requires
`--installed-runtime PATH --database-url URL` and the exact installed account and
decision scope; the full-plan command also requires the installed strategy.
The timestamp must include a timezone and may not exceed either existing canonical
Mandate or Mode expiry. This command does not extend either authority.

Prepare copies of the two installed registries at reviewable candidate paths.
For example, with the existing AG authority ending at 2026-12-01 00:00 Shanghai:

```sh
.venv/bin/python scripts/manage_arch_experts.py activate --registry EXPERT_CANDIDATE --account-id INSTALLED_ACCOUNT --decision-scope INSTALLED_SCOPE --active-until 2026-12-01T00:00:00+08:00 --installed-runtime INSTALLED_CONFIG --database-url DATABASE_URL
.venv/bin/python scripts/manage_arch_full_phase.py activate --registry FULL_PHASE_CANDIDATE --account-id INSTALLED_ACCOUNT --decision-scope INSTALLED_SCOPE --strategy-ref INSTALLED_STRATEGY --active-until 2026-12-01T00:00:00+08:00 --installed-runtime INSTALLED_CONFIG --database-url DATABASE_URL
```

Preparation replays all fourteen exact current qualification receipts without new
provider calls, verifies the installed runtime bundle and candidate profile identity,
and checks current SQL producer, strategy mapping and latest typed Mandate/Mode
IDs, versions, accounts, scope, hashes, validity and expiry in a repeatable-read,
read-only transaction using database time. It records the existing authority IDs,
bundle, producer config version, validation time and cutoff in activation provenance.
Failures leave the candidate unchanged. There is no automatic renewal or SQL write.
Missing or expired authority stays unavailable.

For the operator-authorized standing ten-contract simulation scope, pass
`--standing-authority` to each activation command with the same installed
runtime, database, account and scope arguments. Both exact SQL authority versions
must have an explicit null expiry. The activation record marks the standing
policy and references those versions. The ordinary minute and fixed-timestamp
activation modes remain available for their existing scopes.

After independent review, pause through the canonical owner, prove flat/no working
orders, and use guarded stop. Preserve the old configuration and registry copies.
Activation metadata does not change the fourteen profile payloads or runtime bundle;
retain the existing Mandate/Mode IDs and economic scope. Bind the changed registry
files in a new explicit configuration version and use the official producer
`transition` into `PAUSED_NEW_OPEN` with the expected current generation; do not
`apply` a producer candidate or create replacement authority. Install the reviewed
registry/config files and restart the market, learning and delivery workers with
the new config. Verify fresh Q4, the new exclusive producer, natural Main traces,
old work/report/economic preservation and no exposure before an independently
reviewed ACTIVE transition and canonical resume. At the explicit authority cutoff,
roles stop resolving and canonical owner admission continues to reject expired
Mandate/Mode authority. This is simulation only; role activation grants no execution
permission and does not change instruments, quantity or risk limits.
