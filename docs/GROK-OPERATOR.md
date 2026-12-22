# Grok operator CLI and learning chain

Set `FAO_DATABASE_URL` to the dedicated local PostgreSQL database migrated through `0026_grok_007_stop_fence`. Run commands from this repository with `uv run futures-agent-os operator …`. Every normal command prints one `grok-operator-v1` JSON object on stdout; a failed command exits 1. Times use timezone aware ISO 8601 and monetary quantities are decimal strings.

The CLI uses the restricted `fao_runtime` role. Mutations only enqueue intent and return a durable `operator_task` ID. The single simulation service runs `OperatorProcessor.process_pending` as the business owner; `tasks status` reports the result. The same request ID and content replay the original task; a changed command or content returns `IDEMPOTENCY_CONFLICT`. Request IDs are stable 1–128 character ASCII strings matching `[A-Za-z0-9][A-Za-z0-9_.:-]*`.

Research work keeps the newest qualified context within each five minute bucket and expires with that context. A stale research item is skipped. `RESEARCH_CONTEXT` completion requires a persisted successful proposal decision for the claimed contract and trading day, submitted within the active claim window; its outcome must name that proposal's exact request ID. `NO_TRADE` and a deterministic decision to defer trading count, without requiring a trade. A pending or failed proposal does not complete research work. For `TRADE_REVIEW`, submit the closed episode review with `review submit`; that durable submission completes the matching work item. A generic `tasks complete` response requires an existing closed episode review.

```sh
printf '{}' | uv run futures-agent-os operator account init --request-id account-bootstrap-v1 --input -
uv run futures-agent-os operator tasks status --task-id operator_task_…
uv run futures-agent-os operator account status
uv run futures-agent-os operator account positions
uv run futures-agent-os operator status
printf '{}' | uv run futures-agent-os operator pause --request-id pause-20260922-1 --input -
printf '{}' | uv run futures-agent-os operator resume --request-id resume-20260922-1 --input -
uv run futures-agent-os operator market context
uv run futures-agent-os operator market history --instrument SHFE.AG2612 --as-of 2026-10-08T21:30:00+08:00 --trading-date 2026-10-09 --lookback-minutes 120 --max-records 100
uv run futures-agent-os operator proposal context
uv run futures-agent-os operator proposal context --instrument SHFE.ag2610
uv run futures-agent-os operator proposal submit --request-id proposal-20260922-1 --input proposal.json
printf '{"kind":"RESEARCH_CONTEXT"}' | uv run futures-agent-os operator tasks claim --request-id claim-20260922-1 --input -
uv run futures-agent-os operator tasks status --task-id operator_task_…
uv run futures-agent-os operator tasks complete --request-id complete-20260922-1 --input work-result.json
uv run futures-agent-os operator tasks fail --request-id fail-20260922-1 --input work-failure.json
uv run futures-agent-os operator review pending
uv run futures-agent-os operator review context --fill-id fill_…
uv run futures-agent-os operator review submit --request-id review-20260922-1 --input review.json
uv run futures-agent-os operator lessons query --instrument SHFE.ag2610
uv run futures-agent-os operator lessons validate --request-id validate-20260923-1 --input validation.json
uv run futures-agent-os operator lessons propose-upgrade --request-id upgrade-20260923-1 --input upgrade.json
uv run futures-agent-os operator feedback submit --request-id feedback-20260923-1 --input feedback.json
uv run futures-agent-os operator routine next
printf '{"state_digest":"…","notified":false}' | uv run futures-agent-os operator routine checkin --request-id routine-20260928-0905 --input -
uv run futures-agent-os operator report daily
uv run futures-agent-os operator report daily --trading-date 2026-09-28
uv run futures-agent-os operator report daily --preview
uv run futures-agent-os operator report weekly
uv run futures-agent-os operator report weekly --week-ending 2026-08-29
uv run futures-agent-os operator service status
uv run futures-agent-os operator service start
uv run futures-agent-os operator service stop
uv run futures-agent-os operator service restart
```

`--input -` reads one JSON object from stdin; `--input path.json` reads a UTF-8 file. `account init`, `pause`, and `resume` accept `{}` only. `account init` creates one fixed account with owner configuration and never refreshes its cash. A pause blocks new proposal acceptance while the service keeps protecting existing positions. Resume only clears that block; normal market, rule, account, and risk gates still apply.

After claiming `RESEARCH_CONTEXT`, use its `payload.instrument` with `proposal context --instrument <actual-contract>`. This returns the latest published Q4 context for that contract even when another contract was published later. Recheck `instrument`, `as_of`, `expires_at`, `proposal_eligible`, and `ineligibility_reason` at query time; the context may have advanced since the claim. If it is expired, not yet available, or its contract feed is unhealthy, fail the work item without a trading proposal. The command without `--instrument` remains a global latest-context diagnostic and must not substitute for the claimed instrument. A nonexistent contract context returns `SNAPSHOT_UNAVAILABLE`; a main continuous symbol or malformed instrument returns `INVALID_INSTRUMENT`. Submission still resolves the typed snapshot by exact ID and verifies its hash, freshness, and owner gates.

For a bounded view of consumed Q4 quote history, use `market history --instrument <actual-contract>`. The optional timezone-aware `--as-of` is an inclusive, reproducible cutoff; without it the command captures current UTC time and returns the exact cutoff. The window is `(as-of − lookback, as-of]`, with `--lookback-minutes` limited to 5–360. `--trading-date` selects one exact exchange trading date; otherwise the latest qualifying quote within the window determines that date. Quotes from another trading date or contract are never mixed in. `--max-records` shows the latest 1–200 rows (default 100), while all qualifying rows up to 10,000 contribute to at most 73 five-minute buckets. A denser window returns `HISTORY_DENSITY_LIMIT` rather than partial aggregates; shorten the lookback. Each bucket has sample count, first/last sample time, sampled bid/ask midpoint open/high/low/close, and a `partial_window` flag for a clipped edge. Coverage reports empty bucket starts, maximum intersample gap, and age of the last sample at the cutoff. Empty buckets remain empty: they are not zero prices and do not by themselves prove a feed outage or a trade-free interval. Empty history returns `sample_count=0` and null first/last times. `sampled_quote_midpoint_ohlc_proxy` means **报价中间价采样汇总**, not transaction candles: there are no factual volume or open-interest values. This historical view can be stale and always has `execution_authority=false`; the current 30-second freshness and other owner gates still require a separate `proposal context` before a proposal.

The cutoff also filters the service's durable `processed_at`: a quote with an earlier source `as_of` but consumed after the cutoff is excluded. This makes the output a point-in-time view of what the local service had consumed, within the limits of its recorded timestamps.

Proposal input example, using the exact snapshot ID and hash returned by the instrument-specific `proposal context`:

```json
{
  "snapshot_id": "market_snapshot_00000000-0000-7000-8000-000000000000",
  "snapshot_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "action": "OPEN",
  "direction": "LONG",
  "strategy_version": "grok-bot-discretionary-v1",
  "thesis": "Fresh two-sided quote imbalance supports an opening proposal",
  "invalidation": "The imbalance disappears",
  "target_risk": "100",
  "exit_intent": "Exit if the thesis is invalidated",
  "stop_condition": "Use deterministic owner protection",
  "max_loss": "100",
  "target_exposure": "1"
}
```

The processor resolves the current typed Q4 snapshot and runs the existing deterministic proposal, owner risk, order, and account services. The Bot chooses `LONG` or `SHORT`; the owner retains that direction and computes entry, size, and stop from market and contract rule facts. `grok-bot-discretionary-v1` is the sole code approved proposal protocol strategy version for this simulation route. It does not signify that an experiment was promoted to an active trading strategy. An optional `research_baseline_ref` may name a registered, same-contract, research-only baseline that existed by the snapshot time. It provides attribution in decisions, episodes, and weekly comparisons; it grants no trading permission. The Bot cannot provide risk policy or account values. A stale or mismatched snapshot, pause, insufficient risk headroom, or missing rule fails with a stable task result and no order. This initial route accepts opening proposals; reduction and exit remain protected by the deterministic simulation owner until a typed owner route is added.

A Bot may also submit an explicit decision to abstain: `{"snapshot_id":"market_snapshot_…","snapshot_sha256":"…","action":"NO_TRADE","reason":"No defensible edge at this snapshot"}`. The owner stores a durable `NO_TRADE` decision linked to that exact snapshot and creates no order. This is accepted even while opening proposals are paused.

Use the `episode_id` and final protective `fill_id` returned by `review context`. A closed episode is reconstructed from the accepted Bot proposal, exact then-visible Q4 quote, owner risk decision, entry and all protective exit fills, and reconciled fee/PnL ledger rows. `episode.review_facts` exposes a sourced, bounded view of those facts with source kind, reference, time, digest, and selected payload; it reports the total count and whether the 128-fact display limit truncated details. The full source facts remain in `grok_learning_source_fact`. `review context` reports `ready=false` and `missing` when required facts are incomplete, including an unavailable original market context. `NO_TRADE` has no fill or trade episode. A partial protective exit remains incomplete until the lot has closed in full. The earlier fill-only judgment shape is rejected; it cannot complete review work.

Complete review input:

```json
{
  "episode_id": "trade_episode_00000000-0000-7000-8000-000000000000",
  "fill_id": "fill_00000000-0000-7000-8000-000000000000",
  "claim_request_id": "claim-review-1",
  "judgment": {
    "process_quality": "MIXED",
    "outcome_quality": "POOR",
    "execution_quality": "GOOD",
    "market_path_quality": "UNKNOWN",
    "findings": ["The protective exit followed the stop"],
    "cause_hypotheses": ["Test whether the signal decays after entry"],
    "observation": "The position lost money despite the intended protection",
    "lesson_candidate": {
      "statement": "Inspect signal decay before entry",
      "evidence_requirements": ["Out of sample replay"],
      "scope": ["SHFE.ag2610", "scenario:quote-imbalance"],
      "confidence": "0.4",
      "expiry_policy": "Expire after 30 trading days",
      "validation_plan": "Replay declared entries with costs and an out of sample split"
    }
  }
}
```

The four qualities are `GOOD`, `MIXED`, `POOR`, or `UNKNOWN`. An empty `cause_hypotheses` array is valid when the cause is unknown. `lesson_candidate` is optional; when present, its scope must include the episode instrument. The example's freeform `validation_plan` leaves the candidate unlinked to a bounded experiment. To link a completed experiment, declare the exact immutable binding described in [`GROK-LEARNING.md`](./GROK-LEARNING.md) when creating the candidate. The candidate is research only, with `status=CANDIDATE` and `activation_allowed=false`. `lessons query` lists candidates and any linked experiment records; it does not declare a candidate validated or activate a strategy. The Bot judgment and Reflection are stored separately from immutable system source facts. A review claim must match its current lease. Submission completes the matching review work item and preserves the P3 fill judgment link.

Use `feedback submit` with `{"source_ref":"local-user-note:1","episode_id":"trade_episode_…","feedback":{"kind":"CORRECTION","text":"Test a wider entry filter"}}`. `episode_id` is optional for general preferences. Feedback records the operator supplied user source, stays separate from market and trading facts, and never publishes a Lesson. The same request ID and payload replay the saved result; changing either yields an idempotency conflict.

`tasks claim` accepts `{}` or `{"kind":"RESEARCH_CONTEXT"}` / `{"kind":"TRADE_REVIEW"}` / `{"kind":"DAILY_REPORT"}` / `{"kind":"STRATEGY_COMPARISON"}`. The service creates one research context work item per instrument and five-minute bucket from qualified Q4 snapshots; a protective closing Fill creates a review work item in its transaction. Claims return the work ID, payload, claim request ID, and ten-minute lease in the command task result. Expired research work is skipped. A lost lease can be reclaimed; the earlier claim cannot complete it. `tasks complete` and `tasks fail` accept `{"work_id":"agent_work_task_…","claim_request_id":"claim-…","outcome":{"summary":"…"}}`. For `RESEARCH_CONTEXT`, use `tasks complete` only after `proposal submit` reports `COMPLETED` with a decision, and add `outcome.proposal_request_id` set to that successful proposal's request ID. The owner verifies that the persisted command and decision match the work contract and trading day, fall within the current claim window, and have not completed another research item. If the proposal is unavailable, pending, or failed (including `SNAPSHOT_UNAVAILABLE`), use `tasks fail` with the reason and any proposal error code. Work outcomes remain separate from account, market, fill, and ledger facts. Review work is handled before research work when both are ready.

## Routine, daily report, and service control (GROK-007)

Backlog order is fixed by the owner: ready `TRADE_REVIEW`, `DAILY_REPORT`, and `STRATEGY_COMPARISON` work in due order (review first, then daily report, then weekly comparison at the same time), then `RESEARCH_CONTEXT`. A daily report or weekly comparison is not claimable while a submittable review (`episode_ready=true` in its payload) due at or before it is `PENDING` or `CLAIMED`; a filtered report claim then returns `work=null` and `blocked_by=EARLIER_TRADE_REVIEW`. A review created with `episode_ready=false` (partial protective exit, missing source facts) can never be submitted; it does not hold back reports, and the Bot records it with `tasks fail` and the `missing` reasons. Work whose lease has expired is claimable again and appears in `routine next`. Each claim marks expired research as `EXPIRED` and reports the count in `skipped_expired`, so stale trade judgment work is never handed to the Bot.

`routine next` is a read only projection for one routine cycle. It returns `next_action` (`SERVICE_ATTENTION`, `CLAIM_TRADE_REVIEW`, `CLAIM_DAILY_REPORT`, `CLAIM_STRATEGY_COMPARISON`, `CLAIM_RESEARCH_CONTEXT`, or `IDLE`; research is never suggested while paused or without an eligible context), the first five claimable items, pending counts, `daily_reports_waiting_for_reviews` (blocked daily and weekly reports), `stale_research_to_skip`, a `state_digest` over service, pause, position, and non-research backlog facts, the last check-in, `notify_recommended` (the digest changed since the last check-in), and interval statistics with `field_verified=false`. After acting, the Bot records `routine checkin` with exactly `{"state_digest":"<routine next digest>","notified":true|false}`; the task result includes `interval_seconds` measured from the durable submission times. A new research bucket alone does not change the digest.

Daily reports are frozen by the service. For each weekday the window is `(previous window end, 15:30 Asia/Shanghai]`; the report is frozen only if CONSUMED qualified quotes arrived in that window. Weekends, exchange closures, and outages without quotes fold into the next report, so the calendar template is not consulted. Backfill covers the 31 calendar days before the latest passed cutoff; facts from any older unreported days fold into the first backfilled window instead of being dropped. A report contains reconciled cash (`initial_cash + Σ ledger` must equal account cash, otherwise nothing is frozen), realized PnL and fees, fills labelled `ENTRY` or `PROTECTIVE_EXIT`, open positions with unrealized PnL at the latest exit-side quote not later than the cutoff (bid for long, ask for short), decision counts, closed episodes, research work outcomes, outages, and quote counts. Open positions are reported as unavailable with `FILLS_AFTER_CUTOFF` when later fills or ledger rows would make a current-position reconstruction wrong, or `MARK_UNAVAILABLE_AT_CUTOFF` when the stored mark is newer than the cutoff or missing (only the latest quote per instrument is kept, so a late backfill reports this honestly instead of guessing); each marked lot shows `mark.as_of` and `mark.age_seconds_at_cutoff` so a stale quote is visible. Each frozen report creates one `DAILY_REPORT` work item. `report daily` without a date returns the latest frozen report plus live review status; `--preview` returns an unfrozen view since the last cutoff and is not a deliverable. Acknowledge a claimed report with `tasks complete` and `{"work_id":"…","claim_request_id":"…","outcome":{"report_sha256":"<frozen report_sha256>","summary":"…"}}`; any other digest fails with `REPORT_DIGEST_MISMATCH`, and a missing, blank, or longer than 4000 character `summary` fails with `INVALID_INPUT`. The digest is also in the work payload, so the acknowledgement proves the Bot bound its summary to that exact report, not that it read every row.

Weekly strategy comparisons are frozen every Saturday 10:00 Asia/Shanghai. Windows are contiguous `(previous Saturday cutoff, this Saturday cutoff]`; the first window starts just before account creation. At most eight missed Saturdays are backfilled in one pass, oldest first; later passes continue without skipping a week. A report is frozen even when the week has no fills, so an empty week can still be compared with registered research baselines. It contains the week's simulation aggregates (same cash/ledger reconciliation as a daily report), closed episodes with frozen review qualities and proposal lineage, experiments and their tool metrics, validations, upgrade suggestions, lesson-candidate counts, and registered research baselines at the cutoff. Lists show at most 100 rows each; `sections` states each total, displayed count and truncation status. Frozen and live review quality counts include every linked review. `simulation.proposal_strategy_attribution` counts accepted opening decisions by protocol version, optional research baseline, and Bot direction. Historical decisions with no lineage are counted separately; absent research references remain absent. The report keeps `activation_allowed=false` and `execution_authority=false`. `report weekly` without a date returns the latest frozen week plus live review status; a non-Saturday `--week-ending` fails with `INVALID_WEEK_ENDING`. Acknowledge a claimed comparison with the same `tasks complete` digest shape as a daily report.

`service status|start|stop|restart` operate only the launchd label `com.qiu.futures-agent-os.simulation` from `~/Library/LaunchAgents`. `start`, `stop`, and `restart` first require that the plist `FAO_DATABASE_URL` names the same host, port (default 5432), database, and user as the caller's `FAO_DATABASE_URL`; a URL without host, database, or user, or a test or rehearsal database, gets `SERVICE_DATABASE_MISMATCH` and launchd is not touched. `status` never acts and reports the comparison as `bound_to_this_database`. A launchctl timeout or missing binary returns `SERVICE_CONTROL_FAILED`. `stop` also requires an active pause, no open lots, and no working orders (`SERVICE_STOP_UNSAFE` with reasons such as `PAUSE_REQUIRED`). `restart` requires a running service with a fresh heartbeat and a qualified quote within 120 seconds (`SERVICE_RESTART_UNSAFE` with `SERVICE_NOT_RUNNING_ON_LIVE_QUOTES`, `HEARTBEAT_STALE`, or `NO_FRESH_QUALIFIED_QUOTE`). `start` bootstraps or kickstarts the service. These entry points only control the local simulation process; the result keeps `execution_authority=false`. `pause` / `resume` remain the proposal entry block and do not stop position protection.

The versioned request and response shapes are in [`schemas/grok-operator-v1.json`](../schemas/grok-operator-v1.json). Service results also have one durable `grok_operator_outbox` record per task. No real order routing is available.

The P5 learning chain adds episode review, user feedback, lesson/experiment query, deterministic candidate validation, and proposal-only upgrade suggestions. Research experiments are issued by the separate bounded runner and linked by candidate ID. `lessons query` shows immutable validation verdicts and upgrade suggestions; neither writes an active lesson or strategy version. Strategy upgrade activation remains subject to the existing governance path and explicit user approval. Only commands listed in this page are currently callable.
