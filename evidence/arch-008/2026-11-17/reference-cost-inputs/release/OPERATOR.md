# ARCH-008 proposal reference release

Run commands from the repository root. The lifecycle controls the local simulated pilot. Stage and verify the seven reviewed candidate files before restoring the live checkout's three recorded preimages and removing the four new files. Compare every live digest or absence against plan.json files.before, and every staged digest against files.after. Recheck the running PID, SQL baseline, flat state, authority, and active observation window.

Finalize the reviewed plan after independent release acceptance. Supply the independent review path from its actual location. Finalization reads the frozen plan and staged files, so it remains valid after restoring the checkout.

```sh
d=evidence/arch-008/2026-11-17/reference-cost-inputs/release
.venv/bin/python "$d/prepare_manifest.py" --finalize "$release_review"
PYTHONPATH=src .venv/bin/python "$d/controller.py" --deploy
```

Keep that interactive process open. Send each line after the preceding committed phase succeeds.

```
preflight
pause
stop
install
verify-installed
reference-import
start
clear-stop
```

If clear-stop emits awaiting-new-STARTED, keep the same session and send clear-stop again after the real Main starts. Once clear-stop succeeds, send exit. The controller retains its own stop token in the original session, checks flatness and the exact old PID before unload, then checks the new launch identity, STARTED log offset and two healthy schedulers before clearing the fence. Inspect execution/installed-tests.log, migration.log and execution.jsonl for the actual run.

Within the current applicable observation session, run the fresh paired-source preflight, then canonical resume using a new paired-source read. The source proof, account and authority are rechecked inside the write transaction.

```sh
PYTHONPATH=src .venv/bin/python "$d/controller.py" --check
PYTHONPATH=src .venv/bin/python "$d/controller.py" --resume
```

On a failed gate, inspect the exact phase and retained control state. The post-stop verification, migration, import and start gates retain the owned fence on failure. After successful clear, the account remains paused until canonical resume commits. Do not recycle an earlier closed-session certificate. Use the independent read-only production verifier to record migration, reference rows, current scoped PID, authority/pins, economics, canonical request state, and subsequent natural inputs. A successful maintenance read and resume do not establish ordinary-model uptake or a natural transaction.
