# ARCH-008 strategy data release candidate

Prepared by independent release-preparation identity, GPT-6.1 Sol / medium;
provider metadata NOT_EXPOSED. This document and scripts authorize no execution
and report no qualification, installation or current market readiness.

Five new revision6 expert profiles: main_select, main_synthesize, market_regime,
research, strategy. Preserve the exact other four expert and all five full-phase
profile entries and their original receipts. Product model gpt-6.1-sol / low,
runner, per-role timeout and token ceilings remain unchanged. Only the final
implementation-owner policy is copied; release preparation does not invent it.

## Candidate preparation

Run from repository root with the isolated implementation first on PYTHONPATH:

```
PYTHONPATH=.runtime/arch008-strategy-data-candidate/src .venv/bin/python evidence/arch-008/2026-11-12/strategy-data-decoupling/release/prepare_qualification.py preflight --policy /absolute/final-reviewed-policy.json
```

The default performs only SELECTs and payload validation. `prepare --apply`
writes new candidate registries/policy/contexts in this release directory, never
installed paths. It freezes the latest actual LH main_select run and its full
persisted SNAPSHOT, preserving quote times, as_of, expiry, review and learning
sources. It declares HISTORICAL_QUALIFICATION_INPUT_NOT_LIVE and creates a new
snapshot reference/hash. Trusted policy computes contract registry/assessment;
post-selection roles receive the exact selected binding. MainSelect chooses its
binding or NO_TRADE; no synthetic successful upstream provider is fabricated.
NO_TRADE/DEFER is valid engineering qualification. It proves neither fresh Q4
nor economic strategy performance.

After candidate source independent acceptance, ROOT invokes `qualify --apply
--role ROLE` once per five roles. Every attempt has an immutable receipt file;
failure is retained and does not replace the registry entry. A retry is a new
explicit invocation, never a hidden budget or time-limit increase. Then `summary`
replays all14 receipts without a provider call; `summary --apply` writes the
final immutable report. Current payload/input/output must match and unchanged
entries must equal the baseline registries exactly. Verify no new role remains
at its old revision. Preserve original AG paths/configuration untouched.

`source_manifest.py --candidate ISOLATED_ROOT --path RELATIVE_FILE ...` prints a
reviewable installation manifest. `--apply --output NEW_FILE` only records that
manifest. Include only independently reviewed implementation/UI/test paths;
do not copy the entire isolated tree. Immediately before install, verify every
candidate hash plus every old installed hash and back up exact previous bytes.

## ROOT controlled installation

1. Freeze independently accepted source manifest, policy bytes, 14-receipt replay
   summary, runtime_versions bundle and candidate installed config. The new bundle
   naturally includes complete execution-policy hash, including data contracts.
   Keep original account, scope main-lh-i-simulation, sole proposal protocol,
   LH2701/I2701, Mandate id/version/scope, risk/account configuration, one lot,
   risk1000 and exact expiry 2026-12-11T00:00:00+08:00. Config has binding_version3,
   qualified_run_versions=[new_bundle], original installed registry/policy paths,
   and digest(config without config_version).
2. Before pausing, retain both latest Nov12 actual SNAPSHOT phase_end15:00 and
   source trading_time templates from .runtime/maint003/seed-DCE.LH2701.json and
   seed-DCE.I2701.json, with current aware cutoff. Template source times are Nov11
   historical observations, explicitly not a full future dated calendar or trading
   permit. They show day9-10:15/10:30-11:30/13:30-15, I night21-23 and LH no night.
   ROOT accepts this established closed-window installation evidence after15:00
   and before21:00; expected next I night21:00/LH next actual day is pending fresh
   observed source/calendar in run_live_event_pilot, not a weekday assertion.
   Snapshot/review inputs remain historical and no future source is invented.
3. Canonical pause; wait for COMPLETED and read control paused/no unexpected fence.
   Under control→account locking recheck flat and zero working orders; preserve
   all five baseline economic fingerprints (12 historicalfills, not zero total
   orders). Capture exact producer config/generation/ACTIVE, binding2 and original
   config hash. Never edit account, fills, ledger, Mandate or health for deployment.
4. Stop only launchd com.qiu.futures-agent-os.event-quote-pilot and its precisely
   observed old PID. Verify the job is unloaded and old process absent. Do not
   stop the AG simulation or other workers. Retain the existing direct identity
   startup cache; NaN metadata is not a reason to invent quotes or change source
   times. If startup cannot validate its existing cache, preserve failure.
5. Install only exact reviewed source bytes and qualified registries/final policy
   into original LH/I paths, maintaining backups and compatible current schema.
   Under one DB transaction lock control→account→producer; assert paused, flat,
   original account config, same Mandate and latest binding2 plus exact producer
   expected generation/config. Construct typed AutonomyModeBinding with same id,
   version3, unchanged scope/expiry/authority references and new bundle; compute
   typed binding_hash. INSERT history row, do not UPDATE or delete binding2.
   Use producer_fence.transition on same stable account/scope with expected
   generation, internal-main/new config hash/PAUSED_NEW_OPEN/sole strategy and
   evidence reference. This increments generation and fences old work. Commit
   while service remains stopped/control paused. Install corresponding config
   by atomic replacement. If file/DB consistency fails, leave paused and stopped.
6. Call continuous_activation separately for expert/full_phase using installed
   config, exact DB authority and original Dec11 cutoff; it validates current
   installed SQL producer config, binding3, bundle and all14 provider replays.
   Record installed_authority in each activation. Activation changes no bundle
   because runtime_versions hashes qualified profiles and policy, not activation.
   Recompute runtime/config and reread authority after writes. No daily renewal.
7. Start only the pilot; confirm new PID, STARTED, exact installed config/bundle,
   SQL binding3, producer PAUSED_NEW_OPEN and no inconsistent worker identity.
   Verify no new order/fill/lot and unchanged economic facts. Preserve startup
   failure if any; never convert identity-cache success into execution READY.
8. If closed-window proof, source+DB+activation consistency and process startup
   are all accepted, transition same producer to ACTIVE with explicit current
   expected generation, then canonical resume and read back COMPLETED/unpaused/
   nofence. Canonical resume implementation only rejects a stop fence; source
   freshness is independently enforced by normal JIT owner gates. Restoring the
   pre-existing unpaused authorization during proven closure grants no new
   scope. Do not change health, quote ages or owner checks, and do not assert
   executionREADY. If closure is unproven/current session is open, require usual
   actual fresh-source/readiness review before resuming. Any failure leaves pause.
9. Record installed state separately from PENDING actual next natural input,
   per-contract freshness, selected-role successful judgments and owner behavior.
   No fabricated plan/trade; overall ARCH-008 remains IN_PROGRESS/PENDING.

## Fail-closed rollback

Pause first, verify flat, stop and prove absence of the single current pilot.
Never restore only old source, only old config or only an old producer generation.
Restore the exact compatible source/registry/policy/schema set. Insert a later
same-id binding version referencing the restored bundle; compute a NEW config
hash containing that later binding version; transition same internal-main scope
to PAUSED_NEW_OPEN with expected current generation (increment, never rewind).
Regenerate continuous activations against that actual SQL authority and cutoff.
Start and validate consistency before any canonical resume. Do not resurrect
legacy writer, delete history, restore a stale claim, renew authority or roll
back economic facts. Preserve failed receipts/logs and installation evidence.

These are a ROOT-reviewed sequence, not an unattended combined deploy script.
No script in this preparation task invokes launchctl, writes the DB, changes
operator control, installs runtime source or sends messages.
