# ARCH008 research inputs candidate

This source candidate closes explicit data and hypothesis plumbing gaps. It has
not been installed and does not complete ARCH008. Existing AG2612 authority,
one-lot/risk-1000 limits, December 1 cutoff and disabled real routing remain the
execution boundary. Proposal origination never grants authority or activates a
strategy. `strategy_version` in a research binding is an applicability label;
without independent registry evidence it is not a qualified strategy version.

## Separate facts and proposals

`SourceQuoteReader` retains real consumed bid/ask quote records. Its legacy
`is_trade_bar=false` and `has_volume_or_open_interest=false` flags explicitly
describe `quote_records_only`. Optional research projection runs on the same
READ ONLY REPEATABLE READ connection and actual database cutoff as quote,
account/risk and learning input reads. It attaches actual trade bars separately.
Bar publication belongs to canonical reference data (`fao.research_bar_publication`,
0034); native hypotheses belong to Agent research checkpoints
(`agent_shadow.research_proposal`, 0035). Neither table is an order, strategy
activation or business authorization.

`InstalledResearchProjection` combines exact account/scope/strategy proposal
selection and the separately configured research-bar reader. Bar fields retain
native interval, exact contract, manifests, acquisition/publication times, per-bar
volume and close-OI semantics. RESEARCH permission alone does not authorize
SIMULATION_DECISION. Q2 research bars never replace owner Q4 execution quotes.
The adapter's READY status checks research coverage, not current-market freshness
or a profitable opportunity.

The installed candidate opts into the projection only with explicit
`research_proposals_enabled=true`; optional `research_bars` config supplies
`root`, `duration_seconds`, `min_bars`, `max_bars`. No setting is added to the
currently installed config by this implementation. Once installed, proposals
publish append-only without a new configuration generation for every hypothesis.

## Native proposal preparation

The standalone `scripts/prepare_arch008_research_proposals.py` uses the versioned
`arch008-native-supported-proposals/2` contract over the existing MVP structured
transport and HypothesisSpec contracts. Generic MVP and Main schemas remain
unchanged. It makes one research-only structured
call using the explicit pinned official runner, `gpt-6.1-sol/low`, and a 60-second
timeout. New calls request 50,000 output tokens. The local wrapper separately
checks the 50,000 output-token and 50,000 total-token caps against reported usage.
The provider hard output cap is recorded as `NOT_EXPOSED`. Explicit archived
4,000-output configurations retain their original 32,000 total-token policy.
The adapter retains exact controlled requests,
responses, passive item metadata, failure observations, generated proposals and
validation failures. There is no template fallback and no experiment before
freezing. Full requests, datasets and raw responses remain LOCAL_ONLY under
private `.runtime`; public evidence contains provenance and bounded summaries.

The compiler's exact FOLLOW/daily-close/market-state/metric/threshold constraints
and fixed comparison policy are supplied before request hashing and generation.
The model may return `DECLINE_NO_SUPPORTED_HYPOTHESIS` with no ideas, or propose
one to three ideas; no count, PASS or profitable outcome is forced. Unsupported
generation semantics are distinguished from missing data. The earlier generic
generation call's two rejected outputs and zero-entry catalog remain preserved;
the new contract does not edit or retrofit those hypotheses and never retries
automatically.

```
.venv/bin/python scripts/prepare_arch008_research_proposals.py \
  --registration /absolute/private/registration.json \
  --output /absolute/private/new/catalog.json \
  --runner /absolute/pinned/official/executable \
  --expires-at 2026-11-05T00:00:00+00:00
```

The date above is an example, not an authorization or automatic renewal. Both
catalog and sibling `.run.json` must be new paths. Registration supplies exact
instrument, strategy reference/applicability version, decision scope, horizon and
an authorized historical research episode ID. Preparation adds each actual
native `explicit_hypothesis` and registered `criterion_policy`.

The existing historical SHFE dataset is retrospective research only. Its bars
cannot become current-contract decision fields or forward evidence. The supported
explicit policy is `mvp-r003-relative-comparisons/v1`: only FOLLOW,
`daily-close`, exact episode market condition and `signal_accuracy` are accepted,
and the existing adapter additionally checks its bounded DSL, references and
exact config threshold. INVERT is rejected because legacy verdict logic uses
raw FOLLOW metrics. Unsupported proposals remain recorded failures.

The fixed criterion policy compares signal accuracy and stressed return against
the inverted control and requires positive-fold ratio at least 0.5. Its verdict
is labelled `REGISTERED_RELATIVE_COMPARISONS_NOT_FREE_TEXT_HYPOTHESIS_TRUTH`;
free-text scientific claims are not automatically verified. The label propagates
from freeze to experiment result and later Main learning context. Neither a new
DRAFT nor policy PASS establishes current edge, activation or profitability.

## Publication and exact later replay

`publish_proposal(connection, account_id=..., entry=...)` validates the full
prepared native design, actual receipt reference, exact binding and time limits,
then inserts one content-addressed append-only row. The caller commits only after
native preparation. Repeated identical publication yields one row. The reader
uses the same SQL snapshot, so even a writer with a publication timestamp before
the cutoff remains invisible when it commits after that snapshot begins.

Main can propose a novel opaque research idea without an activation. Executable
candidate readiness with the new catalog requires exactly one matching frozen
native proposal. A `daily-close` proposal requires exact daily research fields
and source decision-use permission; minute bars cannot satisfy that gate.
Unsupported ideas stay research/NEED_MORE_DATA, without forced CANDIDATE.
The existing snapshot artifact hashes nested bar/proposal provenance, so models
can cite that actual allowed source artifact without inventing provider refs or
changing role schemas.

After a natural close, `ExactRegisteredBackend` takes the chosen proposal from
the original frozen pre-trade SNAPSHOT and requires re-preparation to match that
original design exactly. A later publication with an earlier caller-supplied
`prepared_at` cannot retroactively register a trade. Experiment replay uses the
frozen registration, not a changing registry. Legacy explicit template paths
retain prior behavior. Independent review, controlled paused installation and
actual field evidence are still required; isolated tests do not replace them.

Semantic deduplication uses the actual executable test: signal operator,
parameters, market condition, metric, control, horizon, market cutoff, dataset,
compiled window/folds/config and criterion/code policy. Different wording,
evidence references or hypothesis/plan labels cannot count as independent tests.
Generation retains all raw outputs but records duplicate compiled tests as
validation failures. SQL publication has the same uniqueness rule within the
account/scope/strategy, while identical content publication remains idempotent.

## Exact frozen historical experiment

`scripts/replay_arch008_frozen_proposal.py` verifies a supplied single-proposal
catalog's exact bytes and hypothesis identity, then re-prepares the original
design and requires equality before any tool. It defaults to verification only.
The explicit `--execute-experiment` flag makes exactly one bounded invocation
of the existing five deterministic tools; there is no result-based retry,
alternate hypothesis selection, model call, SQL publication or activation.

```
.venv/bin/python scripts/replay_arch008_frozen_proposal.py \
  --catalog /absolute/private/original/catalog.json \
  --catalog-sha256 <full-original-private-catalog-sha256> \
  --hypothesis-ref <exact-original-hypothesis-identity> \
  --output /absolute/private/new/experiment.json \
  --execute-experiment
```

Independent source review precedes an actual invocation. Full input identity,
VERIFIED_BEFORE_TOOLS state, result payload and failure observations remain in
private output/run files. The result must hydrate as exactly five complete tool
runs and retain the original hypothesis, plan and criterion scope. REJECT is
preserved as readily as PASS. This is a retrospective research experiment, not
a natural trade/review episode, forward test or strategy qualification.

## Current exact AG daily stage

The separate current adapter uses 40 actual final AG2612 daily bars, acquired
now and authorized for BACKTEST, rather than remapping the old dominant-series
historical episode. `stage_arch008_current_research.py` publishes only to an
explicit disposable `fao_arch008_current_stage_YYYYMMDD_*` database, observes its
source rows under READ ONLY REPEATABLE READ, derives canonical PIT bytes and
issues a new single-market non-evaluation research view. Existing simulation
cost parameters are explicit scenario assumptions, not historical fee truth.
The original staging snapshot is retained provenance; a later production
publication would have its own actual publication time and MVCC visibility.

`prepare_arch008_current_proposal.py` verifies the hash-pinned stage and retained
typed files without needing the staging database. By default it calls no model;
`--generate-native` is a separately reviewed single bounded Sol/low call. Its
request declares `arch008-daily-treatment-stopped-comparisons/v2`, exact compiler
support, actual current availability, dated target close and the right to decline
before generation. Current advisory expiry cannot exceed that target close.

The new policy uses the existing treatment metric view to apply configured
stopping, then compares accuracy, double-cost stress and positive-fold ratio
over the same retained OOS folds/signal counts and inverted controls. Fewer than
two populated retained folds or five retained signals means NEED_MORE_DATA.
The internal folds remain retrospective research comparisons because the model
sees the derived full-window regime. The old actual raw-comparison REJECT is
preserved under its original policy; it is never relabelled as stop validation.

`agent_shadow.research_proposal_experiment` appends scoped standalone results,
without inventing a closed trade. A known rejected compiled test cannot publish
as a fresh draft. For already published proposals the reader always retrieves
applicable semantic REJECT evidence, even outside its recent-100 summary, and
candidate readiness remains blocked. Raw results stay private; the Main research
snapshot carries bounded scoped summaries and references.

Nov6 candidate uses exact40 real D1 observations Sep3–Nov5 acquired Nov6, with
canonical advisory target Nov6 15:00 CST. Earlier Nov5 stages and DECLINE remain
immutable reproduction evidence. The current factual request includes one bare
eight-column observation table, one aggregate provenance/as-of, actual regime
scores and registered scenario costs before hashing; no experiment outcomes.
Policy v2 exposes FOLLOW and INVERT with correctly swapped retained-fold controls;
v1 remains reproducible and cannot originate new proposals.

Main/specialist model inputs use a compact view while the original full Snapshot
and its digest retain all native frozen registrations, negative results and data
for post-close replay. The empty legacy registry is bypassed only by an exact
original pretrade native binding. A later catalog publication cannot repair a
missing pretrade registration. Expiry blocks new decisions, not replay of an
originally valid closed trade. Synthetic PostgreSQL lifecycle fixtures are
engineering evidence, never field trades or validated market edge.

The standalone adapter is a bounded technical step. Ongoing automatic source
refresh and native hypothesis origination require the separately implemented and
qualified research-refresh lane; static catalog publication alone does not close
the autonomous data/strategy gap. No production migration/install has occurred.

The staged ongoing lane uses a separate research-only profile and migration0036
checkpoint. Its one-call budget is keyed by account/scope/instrument, completed
close, target close and policy; runner/source/profile identity changes cannot
reset that window. A reviewed manual outcome must be imported before serving,
including a failed/unknown attempt and any separately gated technical repair.
Starting the staged worker with the 50,000-token policy requires a fresh native
qualification and activation for that profile.
DECLINE and UNKNOWN are terminal, and the worker never retries origination to
obtain a different hypothesis. Source acquisition retries are independently
bounded. Durable original outcomes may recover a reserved job after restart;
partial output never proves completion.

The fourth LaunchAgent is staged only. It reads the private database env file
through a plain-value parser, not shell expansion, and uses the same lifetime
source datastore root as Main. Research stage/derived files live separately by
window. Research calendar coverage currently ends Nov13; later windows need a
valid canonical extension. All source/model/publication effects end at the
existing Dec1 cutoff. Installing this lane still requires its focused recovery
tests, separate actual synthetic qualification and controlled four-job operation
review. No worker, profile activation or production migration is installed by
staging these files.
