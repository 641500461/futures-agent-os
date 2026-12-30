# Nov16 afternoon canonical resume

Prepared only. Helper: `canonical_resume.py`; exact hashes: `resume-frozen.json`.
No readiness check, production database connection, resume, model call or service
action has been executed by the preparer. `--help` and offline tests only ran.

After independent review, ROOT runs from repository root:

```sh
.venv/bin/python evidence/arch-008/2026-11-16/resumed-validation/deployment/canonical_resume.py --check
```

The default mode is also check. It forces a READ ONLY, REPEATABLE READ transaction,
10-second statement timeout, SELECT-only query wrapper and verified DB identity.
It reads existing product artifacts, never calls an external market-data probe.
A successful check is evidence of its observation time only. Missing, stale,
future, old-process, wrong-scope or non-afternoon product sources refuse readiness.

Only after both actual product SourceFrames pass, ROOT may explicitly run:

```sh
.venv/bin/python evidence/arch-008/2026-11-16/resumed-validation/deployment/canonical_resume.py --execute-reviewed-resume
```

Execute independently rechecks current PID59918, all pinned runtime/config/policy/
registry/rule files, exact account/scope/producer g5 and ModeBinding3/bundle, the
existing typed authority cutoff, paused original request/no fence, and flat/zero
working state. It acquires CONTROL_LOCK_KEY then control→account locks. The fixed
checkpoint SELECT temporarily uses existing `fao_agent_worker` read grants and
returns to `fao_business_owner`; locks remain held by the same transaction. Only
public Port enqueue temporarily uses `fao_runtime`, followed by owner consumption
of the exact sole resume command. No GRANT or permission change occurs.

Both latest ordinary SCHEDULE/MARKET SNAPSHOT artifacts must belong to the new
process interval and exact producer claim, actual contract/trading date and dated
afternoon phase. Their actual product Q4 snapshot, read materialization, quote timestamps and
artifact recording must remain no more than 30 seconds old and not future.
Workflow creation only needs to be after the new PID boundary, nonfuture and
no later than current source materialization; queue age is not source age. Two complete raw proofs are
saved before any mutation and after outcome. Clock checks repeat after potentially
blocking reads and before commit. Research minute-sample sufficiency is not a
resume requirement; every eventual owner order still performs its own JIT gates.

The control must still identify the original pause request. A duplicate completed
resume is accepted without another enqueue/consume only while the control still
identifies that same resume and remains unpaused. A later pause or unknown fence
is refused. Unrelated pending commands are never drained. Failed transactional
guards roll back the command/task/outbox/control changes. No unknown fence clear,
service start/stop, role activation, authority extension or model call is provided.

Offline coverage: actual retained artifact schema with explicitly synthetic
current times; fresh/stale/future provenance fields, wrong scope/instrument/claim,
missing contract, morning and maintenance artifacts, quote validity, later pause,
unknown fence, replay without new effects, and checkpoint read-role restoration.
These fixtures do not prove afternoon live freshness or permission to resume.
