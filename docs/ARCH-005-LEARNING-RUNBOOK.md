# ARCH-005 isolated learning worker

This entrypoint is restricted to disposable `fao_arch005_shadow_*` PostgreSQL databases. It does not install or change a production service, Bot, account authorization, strategy, Prompt, ModelProfile, or default memory. Main remains `gpt-6.1-sol / low`. Development and independent review use `gpt-6.1-sol / medium` per the user override.

The actual ARCH004 `IsolatedPlanRuntime.market_event` commits canonical simulation fills, protection and ledger before any learning work. ARCH005 discovers committed protective exit orders from that same owner database and joins the original full intent. There is no synchronous review hook to fail a successful fill. Polling these durable facts also recovers a process crash between the fill commit and the first worker scan. Canonical plan IDs can have several entry fills/lots; each lot is reviewed only after all partial exits close its entire quantity. Protective exit orders include hard stops, time exits, take profit and canonical risk reduction exits.

`agent_shadow.learning_work` contains only phase, retry and fenced lease state. `fao.arch_learning_episode`, `arch_learning_freeze` and `arch_learning_result` contain append-only application artifacts. The source orders/fills/ledger stay owned by the existing deterministic services. The reviewer reconstructs requested/resolved/current execution facts, fills, market source references and precise fee/PnL ledger entries. It uses the existing `PostTradeReviewer`; quality judgments and causal claims remain UNKNOWN unless independently established. A zero gross PnL close legitimately has no REALIZED_PNL ledger row; fees remain mandatory.

Each `step` advances at most one phase: REVIEW, FREEZE, EXPERIMENT, COMPLETE. The frozen hypothesis, executable plan, dataset, costs/rules, tool configuration, source version, registered applicability and authorization references commit before any tool execution. Existing GROK006 governed PIT data authorization and `MvpR003ExperimentAdapter` run the five deterministic research tools; `hydrate_experiment`, `MemoryCurator`, `assess_linked_experiment` and `GovernanceAgent.inspect` produce candidate, validation and proposal evidence. No activation writer is used. `REJECT` is scoped negative research evidence, not a universal lesson or authority to change configuration.

A registered mapping is explicit input, rather than being inferred from the episode's outcome. Its strategy version is the registered strategy version; it is distinct from the TradePlan version. Example engineering registration:

```json
{
  "instrument": "SHFE.AG2606",
  "strategy_ref": "strategy:test",
  "strategy_version": "arch005-synthetic-engineering-v1",
  "decision_scope": "test-research",
  "horizon": "daily-close",
  "research_episode_id": "r003-ag-uptrend"
}
```

This is an engineering scenario, not a current market opportunity or strategy activation. The frozen historical SHFE dominant-series dataset is Q2 retrospective daily research, with explicit authorization/retention limits; it is never substituted for the execution Q4 quotes. An exact-contract to historical-series mapping is limited to the same exchange/variety and recorded in the freeze. The original hypothesis was specified before execution of the five tools; the later trade does not turn this historical experiment into a forward test or causal explanation of that trade. Missing data or expired authorization leaves `NEED_MORE_DATA` retry work. Seven-day raw Q4 retention does not erase accounting or review source metadata and does not promise old raw quote replay.

Create and migrate only a new disposable database, then execute the worker:

```sh
createdb -h /tmp fao_arch005_shadow_example
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch005_shadow_example?host=/tmp' .venv/bin/alembic upgrade head
.venv/bin/python scripts/run_arch_learning_worker.py \
  --database-url 'postgresql+psycopg://qiu@/fao_arch005_shadow_example?host=/tmp' \
  --registration /absolute/path/registration.json --steps 3
```

Run `--forever --poll-seconds 1` for a persistent polling process under an explicitly chosen isolated process manager. This task does not install that process in production. An empty database has no work. A source close appears on the next poll. A malformed/missing registration leaves FREEZE pending without discarding the already completed review.

Inspect work using `SELECT * FROM agent_shadow.learning_work ORDER BY updated_at`. A failure leaves the phase unchanged, records its error, and backs off thirty seconds. A restart resumes at the last committed phase. A five-minute lease expires after worker loss; another worker increments generation before claiming it. Late results cannot commit under an expired or superseded lease. Backend preparation and execution hold no SQL transaction or account/protection lock. A crash after tools but before result commit can repeat deterministic tools; only one result artifact can commit. Repeated discovery and concurrent workers create one work item per closed lot.

`read_learning_inputs` reads only results recorded by the snapshot cutoff and the same account/instrument. ARCH003 freezes these inputs into the existing research snapshot. The Main consumer compares hypothesis identity, registered strategy identity/version, instrument/decision scope and horizon exactly, then records KEEP, CHANGE or OUT_OF_SCOPE and a reason for each result. Existing Main profiles do not silently gain the changed prompt/schema contract; they require fresh qualification. Learned evidence does not enter the earlier original decision or the owner execution facts.

Reproduce mechanisms and the actual governed historical experiment:

```sh
FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch005_shadow_example?host=/tmp' \
FAO_ARCH005_GOVERNED_EVIDENCE_DIR='evidence/arch-005/reproduction' \
.venv/bin/pytest tests/integration/test_arch_005_learning_postgresql.py
```

The ten mechanism cases use an explicitly precomputed contract fixture. The separately named `test_governed_five_tool_replay_after_durable_freeze` actually runs the authorized existing five tools after the SQL freeze, reruns them for equality, and exports the full chain. Its canonical order/fill/ledger facts use synthetic Q4 market events in the disposable database. This proves isolated mechanisms, not a natural field trade, live profitability or ARCH007/008 deployment acceptance. Tests clean their canonical intent registrations during teardown; the exported chain preserves the exact observed source facts and hashes, and rerunning the command constructs a fresh isolated chain.
