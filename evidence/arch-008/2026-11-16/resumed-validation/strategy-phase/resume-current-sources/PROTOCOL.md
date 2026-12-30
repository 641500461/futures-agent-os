# Strategy 7 source-only maintenance release

The original g7 deployment completed through clear-stop. The operator remained paused and no resume command was created. The old controller exited after its readback and released its advisory lock. The 14:50 LH/I ordinary runs contain six real model receipts. They remain paused-run evidence. The source-only release starts a new process segment on the same g7, binding 4, bundle, 14 profiles and authority expiry.

## Why a source read is needed

The production service updates one shared last-snapshot ID and heartbeat. The LH/I SQL operator context has no rows, and the selected economic-event evidence was last written Nov 12. Ordinary analysis artifacts are accurate for their own source times, but the latest two artifacts were materialized roughly 29 seconds apart. Current market data lives in the running process's `MainMarketIngress`. The capture, normalization, Q4 checks, rolling RAM windows and owner admission logic are unchanged.

Four candidate files implement one fixed local Unix socket endpoint, one atomic RAM accessor, the pilot composition and tests. A request returns a bounded snapshot proof or a scheduler status. The server blocks waiting for requests; it has no periodic probe, quote writes, model port, source subscriptions or order interface. The socket uses the actual process PID. The controller additionally verifies the exact launchd target, first launch, selected program/config bytes, generation, scope, binding and authority, and independently tests the two scheduler threads and error flags. A status report does not update service health.

**Active-phase evidence.** During common daytime phases, both actual instruments must present their current Q4. At night only an actual current iron-ore Q4 in the provider's observed night phase may qualify. Its trading date comes from the provider's dated calendar and can differ from the civil date. The visible governed LH rule must be the fixed day-only version, and there can be no contradictory current LH snapshot. The proof lists LH as outside its scheduled night sessions without certifying any LH quote. Before and after command consumption the source event/availability/ingest/as-of dates remain within 30 seconds, the actual continuous phase must be active, SQL service readiness and both scheduler states are checked. Any changed result rolls back. Explicit observation windows respect the user's 23:00–09:00 quiet period.

**Closed control recovery.** The canonical operator's `resume` checks its durable stop fence and restores its pause flag. Execution still needs owner risk/admission, valid market data and a qualified active phase. A Nov 12 historical restart resumed this control at 18:09 with stale market data and a recovering service. For this Nov 16 incident a narrow, explicit closed-session command is independently gated. It has affirmative date- and instrument-specific evidence:
 
- The Nov 16 14:50 g7 LH/I SNAPSHOT artifacts commit to their full provider-period content digests. Reconstructing their two hashes with the Nov 11 preserved period templates, exact observed trading date, and a separately read provider trading-date table for Nov 16–26 gives the exact two original source refs. The later calendar read retains its true 15:10 acquisition and unknown source publication time. It was not a price query and does not claim to be the old process's RAM. The installed rules contain the same session intervals. `dated-session-match.json` preserves the individual run IDs, artifact hashes and recomputed inputs.
- The overlap of the certified gap ends before the iron night opening auction. DCE conducts that auction in the five minutes before the night open, so this explicit branch is limited to Nov 16 from 15:00 until 20:55 exclusive, and only after the metadata acquisition. This is a current-incident control window, not a new exchange calendar. [DCE Trading Management Measures, CSRC rules database](https://neris.csrc.gov.cn/falvfagui/rdqsHeader/mainbody?navbarId=2&secFutrsLawId=2805291336fd4780a93b6268d93caad0)
- The controller re-reads both exact artifact IDs and source refs, their actual producer claims and ordinary trigger origin. It does not fetch a quote. It separately reads current scheduler status from the new PID. A stale heartbeat or the expected open restart gap is recorded as such. An unexpected outage, contradictory post-close market activity, unhealthy Main, wrong phase, unknown status or changed identity refuses. A before-write proof is saved. The transaction rechecks current time, closed identity, source commitments and Main status after consumption. The receipt records `execution_readiness=NOT_CERTIFIED`, `certified_instruments=[]`. A closed-session control resume produces no natural observations, exchange phase or execution authorization.

## Reproduction

Run `sh evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/resume-current-sources/check.sh -v`. This creates and migrates one temporary `fao_arch004_shadow_pair_*` database, uses fake launchd and real Q4/SQL/Unix-socket components, and removes its temporary DB and workspace. None of the tests make real model/provider calls. To reproduce the date match, run `attest_session.py` against the existing raw files from the repository root; a new provider read is unnecessary. The four-file candidate lives under `.runtime/arch008-ram-pair-candidate`. Its product preimages, postimages and fixed identity inputs are in `manifest.json`.

## ROOT execution after exact independent review

From the repository root, check the hashes using `shasum -a 256 -c evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/resume-current-sources/review-inputs.sha256`. The following controller commands use the repository's `.venv/bin/python -u` and the script `evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/resume-current-sources/controller.py`.

1. Start `--deploy` with persistent stdin. Send one phase at a time: `preflight`, `stop`, `install`, `verify-installed`, `start`, `clear-stop`, `exit`. Stop only the original 61463 while paused and flat. Stop obtains a **new** incident-owned fence and holds the owner control/account locks for shutdown and check. No old stop token exists or is adopted. A short launchd transition is polled until actual target unload and old PID exit. Four reviewed files are installed, all original bytes retained in `execution/before`. Confirm the installed tests, the new first-run PID, same exact STARTED record and clear-stop receipt. The account remains paused, the fence is clear, and no new mode or generation was created. If `awaiting-new-STARTED` appears, retain that session and repeat the same phase once the record arrives.
2. During the verified Nov 16 afternoon gap only: run `--check-closed`, inspect the dated gap/zero certified instruments/Main and service evidence, then `--resume-closed` for the original one-time canonical resume request. Each uses a new process and no stop token. During a live applicable phase instead use `--check` and `--resume`; they require real current data from the running pilot. The two modes use the same idempotent request and verify the durable control row and command. Never use a closure proof to attest to a trading window.
3. Preserve the execution log plus pre-write proof, SQL commit result and current readback. Natural post-resume runs for both instruments are separate field evidence. Neither readiness branch triggers Main research or authorizes a simulated order.

If an installation stage fails after fence acquisition, keep pause/fence and inspect original hashes/target/PID/input facts before a reviewed continuation. If source acceptance fails, leave the existing paused state in place; no retry is a trade authorization. There is no automatic overnight observer in this release.

### Shell entry points

Run each authorized action from this exact working directory. The live product interpreter must import from the live checkout throughout deployment; the candidate tree is only the byte-copy source. At `--deploy` keep stdin open and send each phase only after the preceding phase succeeds.

```sh
cd /Users/qiu/work/futures-agent-os
export PYTHONPATH=/Users/qiu/work/futures-agent-os/src
pair_controller=evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/resume-current-sources/controller.py
shasum -a 256 -c evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/resume-current-sources/review-inputs.sha256
.venv/bin/python -u "$pair_controller" --deploy
```

After `clear-stop` succeeds and the deployment session exits, use these two separate invocations only inside the certified Nov 16 closed interval:

```sh
.venv/bin/python -u "$pair_controller" --check-closed
.venv/bin/python -u "$pair_controller" --resume-closed
```

In an actual applicable active phase the corresponding options are `--check` and `--resume`. The IPC `H` opcode returns only Main thread states and the exact process/config identity; it never invokes market reads. The `S` opcode reads real RAM snapshots and attaches the same scheduler status. Closed checks use only `H`; active checks use `S` and recheck `H` before commit. The program has no automatic retry loop or scheduling action for `--check*` or `--resume*`.
