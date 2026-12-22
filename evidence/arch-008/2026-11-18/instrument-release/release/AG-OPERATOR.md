# Existing AG job compatibility and worker scope

The AG job retains config `cabb18f5…`, Mode1, generation20, original scope `prod-ag2612-simulation`, exact AG2612 instrument, original Mandate/quantity/risk/cutoff, and bundle `1a5f4ef…`. `ag-passive-compatibility.json` records 14 successful original receipt replays using the new candidate source. It is compatibility evidence, not new market readiness or fresh qualification.

The AG source process does not need an authority transition for this source-compatible release. The pilot controller applies the schema-only 0036→0037→0038 migration to the existing AG database, verifies its economy/control before and after, and leaves its current process and operator state alone. An AG source restart is deferred unless root identifies a concrete need and can prove its existing readiness/control restoration independently; AG readiness is not a pilot blocker. The live source on disk will use the new generic implementation on its next ordinary service restart. Do not claim the old PID loaded new Python definitions.

The existing research-refresh job is a separate research-only worker. Preserve launchd label `sg.fao.arch008.research-refresh`, old `--config .runtime/arch008-research-inputs/provider-environment-v4/research-config.json`, database-env file, output root, credential path, grant rights/expiry and AG scope. Install the explicitly scoped staged config at that same original target; it references the newly verified private qualification and activation artifacts. The release manifest records the exact preimage and new image. It does not modify the plist.

Root's exact refresh-worker sequence is:

1. Read launchd's original PID/runs/arguments and the private config preimage. Inspect research jobs for a running lease; do not convert running jobs to success. Keep root's original process/lease facts in Evidence.
2. `launchctl bootout gui/501/sg.fao.arch008.research-refresh` and confirm old PID exits and job is unloaded. This is research-only stop; do not pause/revoke the AG producer or alter economic truth.
3. Run the pilot controller's install and verify-installed phases. Its passive post-install command executes `scripts/run_arch008_research_refresh.py --config ORIGINAL_CONFIG --database-env-file ORIGINAL_DB_ENV` with no `--serve`, `--run-once`, or `--qualify-synthetic`; it must pass under installed production source before any refresh restart. The isolated copy correctly rejects production roots, so that path check belongs here.
4. After pilot migrations succeed, root may `launchctl bootstrap gui/501 /Users/qiu/Library/LaunchAgents/sg.fao.arch008.research-refresh.plist` and verify exactly one new process with the original arguments and explicitly scoped config. Preserve existing job outcomes and recovery/lease semantics. Do not manually trigger a model job or create an automation.
5. Read back AG control/config/generation and five economic fingerprints against the baseline. Record new worker start separately from natural research execution; startup alone is not research completion.

If passive verification or startup fails, leave this research-only job unloaded and report the failure. Do not silently revert qualifications, expand scope, drain unrelated jobs, or treat the AG worker issue as pilot Q4 evidence.
